use super::bus::Pattern;
use super::types::Event;
use rusqlite::{Connection, OptionalExtension};
use std::path::Path;
use std::sync::Mutex;

/// Loja persistente de eventos em SQLite (WAL).
///
/// Espelho mínimo e compatível do schema Python (`events`):
/// `event_id, kind, source, severity, payload, dedup_key, correlation_id, created_at, recorded_at`.
///
/// Todas as operações são serializadas por um `Mutex` (uma única conexão por
/// processo), eliminando `database is locked` sem a necessidade de pool.
pub struct EventStore {
    conn: Mutex<Connection>,
}

impl EventStore {
    pub fn open<P: AsRef<Path>>(path: P) -> Result<Self, rusqlite::Error> {
        let conn = Connection::open(path)?;
        conn.execute_batch(
            "PRAGMA journal_mode = WAL; PRAGMA synchronous = NORMAL; PRAGMA busy_timeout = 5000;",
        )?;
        conn.execute(
            "CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT NOT NULL UNIQUE,
                kind TEXT NOT NULL,
                source TEXT NOT NULL,
                severity TEXT NOT NULL,
                payload TEXT NOT NULL,
                dedup_key TEXT,
                correlation_id TEXT,
                created_at TEXT NOT NULL,
                recorded_at TEXT NOT NULL
            )",
            [],
        )?;
        conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_events_kind_created ON events(kind, created_at DESC)",
            [],
        )?;
        conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_events_dedup ON events(dedup_key, created_at DESC)",
            [],
        )?;
        conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_events_correlation ON events(correlation_id)",
            [],
        )?;
        conn.execute_batch(
            "CREATE TABLE IF NOT EXISTS event_subscribers (
                subscriber_id TEXT PRIMARY KEY,
                patterns TEXT NOT NULL,
                last_acked_row_id INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS event_deliveries (
                subscriber_id TEXT NOT NULL,
                event_row_id INTEGER NOT NULL,
                event_id TEXT NOT NULL,
                acknowledged_at TEXT,
                PRIMARY KEY (subscriber_id, event_row_id)
            );
            CREATE INDEX IF NOT EXISTS ix_event_deliveries_pending
                ON event_deliveries(subscriber_id, acknowledged_at, event_row_id);",
        )?;
        Ok(Self {
            conn: Mutex::new(conn),
        })
    }

    /// Insere um evento, respeitando dedup dentro da janela configurada.
    /// Retorna `(evento_armazenado, inserido)`.
    pub fn append(
        &self,
        event: &Event,
        dedup_window_seconds: i64,
    ) -> Result<(Event, bool), rusqlite::Error> {
        let payload_json = serde_json::to_string(&event.payload).unwrap_or_default();
        let dedup_key = event.dedup_key();

        let mut conn = self.conn.lock().unwrap();
        let tx = conn.transaction()?;

        // Dedup: evento equivalente dentro da janela já existe?
        if let Some(key) = &dedup_key {
            let cutoff = chrono_utc_minus_seconds(dedup_window_seconds);
            let row: Option<String> = tx
                .prepare("SELECT event_id FROM events WHERE dedup_key = ?1 AND created_at >= ?2 ORDER BY id DESC LIMIT 1")?
                .query_row([key, &cutoff], |r| r.get(0))
                .optional()?;
            if row.is_some() {
                tx.commit()?;
                return Ok((event.clone(), false));
            }
        }

        let recorded_at = now_iso();
        tx.execute(
            "INSERT INTO events (event_id, kind, source, severity, payload, dedup_key, correlation_id, created_at, recorded_at)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9)",
            rusqlite::params![
                event.event_id,
                event.kind,
                event.source,
                event.severity,
                payload_json,
                dedup_key,
                event.correlation_id,
                event.created_at,
                recorded_at,
            ],
        )?;
        let event_row_id = tx.last_insert_rowid();
        let subscribers = {
            let mut statement = tx.prepare(
                "SELECT subscriber_id, patterns FROM event_subscribers ORDER BY subscriber_id",
            )?;
            let rows = statement.query_map([], |row| {
                Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?))
            })?;
            rows.collect::<Result<Vec<_>, _>>()?
        };
        for (subscriber_id, patterns) in subscribers {
            if patterns
                .split('\n')
                .any(|raw| Pattern::new(raw).is_ok_and(|pattern| pattern.matches(&event.kind)))
            {
                tx.execute(
                    "INSERT OR IGNORE INTO event_deliveries
                     (subscriber_id, event_row_id, event_id, acknowledged_at)
                     VALUES (?1, ?2, ?3, NULL)",
                    rusqlite::params![subscriber_id, event_row_id, event.event_id],
                )?;
            }
        }
        tx.commit()?;
        Ok((event.clone(), true))
    }

    /// Registra uma inscrição durável. A lista de padrões não pode mudar
    /// silenciosamente para o mesmo subscriber_id, pois isso alteraria o
    /// conjunto de eventos associado ao cursor persistido.
    pub fn register_subscriber(
        &self,
        subscriber_id: &str,
        patterns: &[String],
        replay_existing: bool,
    ) -> Result<(), rusqlite::Error> {
        if subscriber_id.is_empty()
            || subscriber_id.len() > 128
            || !subscriber_id
                .chars()
                .all(|c| c.is_ascii_alphanumeric() || matches!(c, '-' | '_' | '.' | ':'))
        {
            return Err(rusqlite::Error::InvalidParameterName(
                "subscriber_id must be 1-128 safe ASCII characters".to_string(),
            ));
        }
        if patterns.is_empty() || patterns.len() > 64 {
            return Err(rusqlite::Error::InvalidParameterName(
                "patterns must contain between 1 and 64 entries".to_string(),
            ));
        }
        let mut normalized = patterns.to_vec();
        for pattern in &normalized {
            if pattern.len() > 256 {
                return Err(rusqlite::Error::InvalidParameterName(
                    "subscription pattern is too long".to_string(),
                ));
            }
            Pattern::new(pattern).map_err(|_| {
                rusqlite::Error::InvalidParameterName("invalid subscription pattern".to_string())
            })?;
        }
        normalized.sort();
        normalized.dedup();
        let pattern_set = normalized.join("\n");

        let mut conn = self.conn.lock().unwrap();
        let tx = conn.transaction()?;
        let existing: Option<String> = tx
            .query_row(
                "SELECT patterns FROM event_subscribers WHERE subscriber_id = ?1",
                [subscriber_id],
                |row| row.get(0),
            )
            .optional()?;
        if let Some(existing) = existing {
            if existing != pattern_set {
                return Err(rusqlite::Error::InvalidParameterName(
                    "durable subscriber patterns cannot change".to_string(),
                ));
            }
            tx.commit()?;
            return Ok(());
        }

        let now = now_iso();
        tx.execute(
            "INSERT INTO event_subscribers
             (subscriber_id, patterns, last_acked_row_id, created_at, updated_at)
             VALUES (?1, ?2, 0, ?3, ?3)",
            rusqlite::params![subscriber_id, pattern_set, now],
        )?;
        if replay_existing {
            let existing_events = {
                let mut statement =
                    tx.prepare("SELECT id, event_id, kind FROM events ORDER BY id ASC")?;
                let rows = statement.query_map([], |row| {
                    Ok((
                        row.get::<_, i64>(0)?,
                        row.get::<_, String>(1)?,
                        row.get::<_, String>(2)?,
                    ))
                })?;
                rows.collect::<Result<Vec<_>, _>>()?
            };
            for (row_id, event_id, kind) in existing_events {
                if normalized
                    .iter()
                    .any(|raw| Pattern::new(raw).is_ok_and(|pattern| pattern.matches(&kind)))
                {
                    tx.execute(
                        "INSERT INTO event_deliveries
                         (subscriber_id, event_row_id, event_id, acknowledged_at)
                         VALUES (?1, ?2, ?3, NULL)",
                        rusqlite::params![subscriber_id, row_id, event_id],
                    )?;
                }
            }
        }
        tx.commit()
    }

    /// Lista entregas ainda não reconhecidas na ordem persistida do store.
    pub fn pending_for_subscriber(
        &self,
        subscriber_id: &str,
        limit: i64,
    ) -> Result<Vec<Event>, rusqlite::Error> {
        if limit <= 0 || limit > 1000 {
            return Err(rusqlite::Error::InvalidParameterName(
                "limit must be between 1 and 1000".to_string(),
            ));
        }
        let conn = self.conn.lock().unwrap();
        let mut statement = conn.prepare(
            "SELECT e.event_id, e.kind, e.source, e.severity, e.payload,
                    e.dedup_key, e.correlation_id, e.created_at
             FROM event_deliveries d
             JOIN events e ON e.id = d.event_row_id
             WHERE d.subscriber_id = ?1 AND d.acknowledged_at IS NULL
             ORDER BY d.event_row_id ASC LIMIT ?2",
        )?;
        let rows = statement.query_map(rusqlite::params![subscriber_id, limit], |row| {
            Ok(Event {
                event_id: row.get(0)?,
                kind: row.get(1)?,
                source: row.get(2)?,
                severity: row.get(3)?,
                payload: serde_json::from_str(&row.get::<_, String>(4)?)
                    .unwrap_or(serde_json::Value::Null),
                dedup: row.get::<_, Option<String>>(5)?.is_some(),
                correlation_id: row.get(6)?,
                created_at: row.get(7)?,
            })
        })?;
        rows.collect()
    }

    /// Reconhece apenas a entrega pendente mais antiga. Repetir o ACK já
    /// confirmado é idempotente; ACK fora de ordem é recusado.
    pub fn acknowledge(
        &self,
        subscriber_id: &str,
        event_id: &str,
    ) -> Result<bool, rusqlite::Error> {
        let mut conn = self.conn.lock().unwrap();
        let tx = conn.transaction()?;
        let Some((row_id, acknowledged_at)) = tx
            .query_row(
                "SELECT e.id, d.acknowledged_at
                 FROM event_deliveries d
                 JOIN events e ON e.id = d.event_row_id
                 WHERE d.subscriber_id = ?1 AND d.event_id = ?2",
                rusqlite::params![subscriber_id, event_id],
                |row| Ok((row.get::<_, i64>(0)?, row.get::<_, Option<String>>(1)?)),
            )
            .optional()?
        else {
            return Ok(false);
        };
        let Some(_last_acked) = tx
            .query_row(
                "SELECT last_acked_row_id FROM event_subscribers WHERE subscriber_id = ?1",
                [subscriber_id],
                |row| row.get::<_, i64>(0),
            )
            .optional()?
        else {
            return Ok(false);
        };
        if acknowledged_at.is_some() {
            tx.commit()?;
            return Ok(true);
        }
        let first_pending: Option<i64> = tx
            .query_row(
                "SELECT event_row_id FROM event_deliveries
                 WHERE subscriber_id = ?1 AND acknowledged_at IS NULL
                 ORDER BY event_row_id ASC LIMIT 1",
                [subscriber_id],
                |row| row.get(0),
            )
            .optional()?;
        if first_pending != Some(row_id) {
            return Ok(false);
        }
        let now = now_iso();
        tx.execute(
            "UPDATE event_deliveries SET acknowledged_at = ?3
             WHERE subscriber_id = ?1 AND event_row_id = ?2 AND acknowledged_at IS NULL",
            rusqlite::params![subscriber_id, row_id, now],
        )?;
        tx.execute(
            "UPDATE event_subscribers SET last_acked_row_id = ?2, updated_at = ?3
             WHERE subscriber_id = ?1 AND last_acked_row_id < ?2",
            rusqlite::params![subscriber_id, row_id, now],
        )?;
        tx.commit()?;
        Ok(true)
    }

    pub fn subscriber_cursor(&self, subscriber_id: &str) -> Result<Option<i64>, rusqlite::Error> {
        let conn = self.conn.lock().unwrap();
        conn.query_row(
            "SELECT last_acked_row_id FROM event_subscribers WHERE subscriber_id = ?1",
            [subscriber_id],
            |row| row.get(0),
        )
        .optional()
    }

    pub fn count(&self) -> Result<i64, rusqlite::Error> {
        let conn = self.conn.lock().unwrap();
        conn.query_row("SELECT COUNT(*) FROM events", [], |r| r.get(0))
    }

    pub fn query_by_kind(&self, kind: &str, limit: i64) -> Result<Vec<Event>, rusqlite::Error> {
        let conn = self.conn.lock().unwrap();
        let mut stmt = conn.prepare(
            "SELECT event_id, kind, source, severity, payload, dedup_key, correlation_id, created_at FROM events
             WHERE kind = ?1 ORDER BY created_at DESC, id DESC LIMIT ?2",
        )?;
        let rows = stmt.query_map(rusqlite::params![kind, limit], |r| {
            Ok(Event {
                event_id: r.get(0)?,
                kind: r.get(1)?,
                source: r.get(2)?,
                severity: r.get(3)?,
                payload: serde_json::from_str(&r.get::<_, String>(4)?)
                    .unwrap_or(serde_json::Value::Null),
                dedup: r.get::<_, Option<String>>(5)?.is_some(),
                correlation_id: r.get(6)?,
                created_at: r.get(7)?,
            })
        })?;
        let mut out = Vec::new();
        for row in rows {
            out.push(row?);
        }
        Ok(out)
    }

    pub fn integrity_check(&self) -> Result<String, rusqlite::Error> {
        let conn = self.conn.lock().unwrap();
        conn.query_row("PRAGMA quick_check", [], |r| r.get(0))
    }
}

fn now_iso() -> String {
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .expect("relógio");
    crate::events::types::chrono_naive_utc(now.as_secs(), now.subsec_nanos())
}

fn chrono_utc_minus_seconds(seconds: i64) -> String {
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .expect("relógio");
    let secs = now.as_secs() as i64 - seconds;
    let nanos = now.subsec_nanos();
    crate::events::types::chrono_naive_utc(secs as u64, nanos)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn append_and_count() {
        let store = EventStore::open(":memory:").unwrap();
        let ev = Event::new("system.started", "test", serde_json::json!({"pid": 1}));
        let (_, inserted) = store.append(&ev, 86400).unwrap();
        assert!(inserted);
        assert_eq!(store.count().unwrap(), 1);

        // Segundo evento idêntico dentro da janela não é inserido (dedup).
        let ev2 = Event::new("system.started", "test", serde_json::json!({"pid": 1}));
        let (_, inserted2) = store.append(&ev2, 86400).unwrap();
        assert!(!inserted2);
        assert_eq!(store.count().unwrap(), 1);
    }

    #[test]
    fn query_by_kind() {
        let store = EventStore::open(":memory:").unwrap();
        store
            .append(
                &Event::new("system.started", "a", serde_json::json!({})),
                86400,
            )
            .unwrap();
        store
            .append(
                &Event::new("agent.task.started", "b", serde_json::json!({})),
                86400,
            )
            .unwrap();
        let rows = store.query_by_kind("system.started", 10).unwrap();
        assert_eq!(rows.len(), 1);
        assert_eq!(rows[0].payload, serde_json::json!({}));
        assert_eq!(rows[0].severity, "info");
        assert_eq!(rows[0].source, "a");
    }

    #[test]
    fn durable_subscriber_filters_and_acknowledges_in_order() {
        let store = EventStore::open(":memory:").unwrap();
        store
            .register_subscriber("runtime:consumer", &["system.*".into()], false)
            .unwrap();
        let first = Event::new("system.started", "test", serde_json::json!({"n": 1}));
        let ignored = Event::new("agent.started", "test", serde_json::json!({"n": 2}));
        let second = Event::new("system.stopped", "test", serde_json::json!({"n": 3}));
        store.append(&first, 0).unwrap();
        store.append(&ignored, 0).unwrap();
        store.append(&second, 0).unwrap();

        let pending = store
            .pending_for_subscriber("runtime:consumer", 10)
            .unwrap();
        assert_eq!(
            pending
                .iter()
                .map(|event| event.event_id.as_str())
                .collect::<Vec<_>>(),
            vec![first.event_id.as_str(), second.event_id.as_str()]
        );
        assert!(!store
            .acknowledge("runtime:consumer", &ignored.event_id)
            .unwrap());
        assert!(!store
            .acknowledge("runtime:consumer", &second.event_id)
            .unwrap());
        assert!(store
            .acknowledge("runtime:consumer", &first.event_id)
            .unwrap());
        assert!(store
            .acknowledge("runtime:consumer", &first.event_id)
            .unwrap());
        assert_eq!(
            store
                .pending_for_subscriber("runtime:consumer", 10)
                .unwrap()[0]
                .event_id,
            second.event_id
        );
        assert!(store
            .acknowledge("runtime:consumer", &second.event_id)
            .unwrap());
        assert!(store
            .pending_for_subscriber("runtime:consumer", 10)
            .unwrap()
            .is_empty());
    }

    #[test]
    fn durable_subscriber_replays_history_and_persists_acknowledgements() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("events.db");
        let first = Event::new("system.started", "test", serde_json::json!({}));
        let second = Event::new("system.ready", "test", serde_json::json!({}));
        {
            let store = EventStore::open(&path).unwrap();
            store.append(&first, 0).unwrap();
            store
                .register_subscriber("runtime:history", &["system.*".into()], true)
                .unwrap();
            assert!(store
                .acknowledge("runtime:history", &first.event_id)
                .unwrap());
            store.append(&second, 0).unwrap();
        }
        let store = EventStore::open(&path).unwrap();
        let pending = store.pending_for_subscriber("runtime:history", 10).unwrap();
        assert_eq!(pending.len(), 1);
        assert_eq!(pending[0].event_id, second.event_id);
        assert!(store
            .subscriber_cursor("runtime:history")
            .unwrap()
            .is_some());
        assert!(store
            .register_subscriber("runtime:history", &["system.*".into()], false)
            .is_ok());
        assert!(store
            .register_subscriber("runtime:history", &["agent.*".into()], false)
            .is_err());
    }
}
