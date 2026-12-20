//! Against a real headless Blender: `BLENDER_EXE=<blender> cargo test -- --ignored`.

use bmcp::bridge::Client;
use bmcp::{headless, proto, session};
use serde_json::{Value, json};
use std::io::Write;
use std::net::TcpStream;
use std::path::{Path, PathBuf};
use std::process::Child;
use std::time::{Duration, Instant};

struct Blender {
    child: Child,
    home: PathBuf,
}

impl Drop for Blender {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
        let _ = std::fs::remove_dir_all(&self.home);
    }
}

fn start() -> (Blender, session::Session) {
    let exe = std::env::var_os("BLENDER_EXE").expect("set BLENDER_EXE");
    let home = std::env::temp_dir().join(format!("bmcp-it-{}", std::process::id()));
    std::fs::create_dir(&home).expect("fresh test folder");
    let addon = Path::new(env!("CARGO_MANIFEST_DIR")).join("addon");
    let child = headless::command(Path::new(&exe), &addon, None)
        .env("BMCP_HOME", &home)
        .stdout(std::process::Stdio::null())
        .spawn()
        .expect("start Blender");
    let b = Blender { child, home };
    let deadline = Instant::now() + Duration::from_secs(60);
    loop {
        if let Some(s) = session::list(&b.home.join("sessions")).pop() {
            return (b, s);
        }
        assert!(Instant::now() < deadline, "no session file after 60 s");
        std::thread::sleep(Duration::from_millis(200));
    }
}

fn executed(s: &session::Session) -> u64 {
    let v: Value = Client::connect(s).unwrap().call("ping", json!({})).unwrap();
    v["executed"].as_u64().unwrap()
}

#[test]
#[ignore = "needs BLENDER_EXE"]
fn bridge_against_real_blender() {
    let (_blender, s) = start();

    // Authenticated round trip, and a one-line error for an unknown op.
    let mut c = Client::connect(&s).unwrap();
    let v = c.call("ping", json!({})).unwrap();
    assert!(v["blender"].as_str().unwrap().starts_with('5'), "{v}");
    let err = c.call("nope", json!({})).unwrap_err();
    assert!(err.len() <= 200 && err.contains("unknown op"), "{err}");
    let before = executed(&s);

    // Wrong key: refused, nothing executed.
    let mut wrong = s.clone();
    wrong.key[0] ^= 1;
    assert!(Client::connect(&wrong).is_err());

    // Garbage before the handshake, then an oversized frame after it: dropped, Blender alive.
    let mut raw = TcpStream::connect(("127.0.0.1", s.port)).unwrap();
    raw.write_all(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
        .unwrap();
    drop(raw);
    let mut raw = TcpStream::connect(("127.0.0.1", s.port)).unwrap();
    proto::client_handshake(&mut raw, &s.key).unwrap();
    raw.write_all(&u32::MAX.to_be_bytes()).unwrap();
    raw.set_read_timeout(Some(Duration::from_secs(5))).unwrap();
    assert!(proto::read_frame(&mut raw, 1024).is_err());

    // Only the ping of `executed` itself ran in between.
    assert_eq!(executed(&s), before + 1);
}
