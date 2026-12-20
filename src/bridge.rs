//! Authenticated client to a running Blender: one request frame, one reply frame.

use crate::proto::{self, MAX_FRAME};
use crate::session::{self, Session};
use serde_json::{Value, json};
use std::io;
use std::net::{SocketAddr, TcpStream};
use std::time::Duration;

const CONNECT_TIMEOUT: Duration = Duration::from_secs(2);
/// Long enough for a render; the add-on gives up on its side after the same delay.
pub const CALL_TIMEOUT: Duration = Duration::from_secs(300);

pub struct Client {
    stream: TcpStream,
    next_id: u64,
    pub pid: u32,
}

impl Client {
    pub fn connect(s: &Session) -> io::Result<Self> {
        let addr = SocketAddr::from(([127, 0, 0, 1], s.port));
        let mut stream = TcpStream::connect_timeout(&addr, CONNECT_TIMEOUT)?;
        stream.set_nodelay(true)?;
        stream.set_read_timeout(Some(CONNECT_TIMEOUT))?;
        proto::client_handshake(&mut stream, &s.key)?;
        stream.set_read_timeout(Some(CALL_TIMEOUT))?;
        Ok(Self {
            stream,
            next_id: 1,
            pid: s.pid,
        })
    }

    /// Connects to the Blender named by `BMCP_PID`, else to the newest live session.
    /// Session files whose port refuses connections are stale (Blender gone) and removed.
    pub fn connect_default() -> Result<Self, String> {
        let wanted = std::env::var("BMCP_PID").ok();
        for s in session::list(&session::dir()) {
            if wanted.as_deref().is_some_and(|w| w != s.pid.to_string()) {
                continue;
            }
            match Self::connect(&s) {
                Ok(c) => return Ok(c),
                Err(e) if e.kind() == io::ErrorKind::ConnectionRefused => {
                    let _ = std::fs::remove_file(&s.path);
                }
                Err(e) => return Err(format!("Blender pid {}: {e}", s.pid)),
            }
        }
        Err("no Blender running bmcp (enable the add-on, or run `bmcp headless`)".into())
    }

    /// Runs one op; `Err` holds the add-on's one-line error or a transport error.
    pub fn call(&mut self, op: &str, args: Value) -> Result<Value, String> {
        let id = self.next_id;
        self.next_id += 1;
        let req = json!({"id": id, "op": op, "args": args}).to_string();
        proto::write_frame(&mut self.stream, req.as_bytes()).map_err(|e| e.to_string())?;
        let raw = proto::read_frame(&mut self.stream, MAX_FRAME).map_err(|e| e.to_string())?;
        let mut reply: Value = serde_json::from_slice(&raw).map_err(|e| e.to_string())?;
        if reply["id"] != id {
            return Err("reply out of order".into());
        }
        match reply.get_mut("err").map(Value::take) {
            Some(Value::String(e)) => Err(e),
            Some(e) => Err(e.to_string()),
            None => Ok(reply.get_mut("ok").map(Value::take).unwrap_or(Value::Null)),
        }
    }
}
