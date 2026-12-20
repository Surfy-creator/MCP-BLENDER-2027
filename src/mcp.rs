//! MCP over stdio, dual-era: modern 2026-07-28 (stateless, `server/discover`, version in
//! each request's `_meta`) and legacy `initialize` clients. Newline-delimited JSON-RPC.

use crate::tools;
use serde_json::{Value, json};
use std::io::{self, BufRead, Write};

const MODERN: &str = "2026-07-28";
const LEGACY: [&str; 4] = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"];
const META_VERSION: &str = "io.modelcontextprotocol/protocolVersion";
const META_CAPS: &str = "io.modelcontextprotocol/clientCapabilities";
/// A JSON-RPC line longer than this is refused (tool arguments are small).
const MAX_LINE: usize = 4 << 20;

pub fn serve() -> io::Result<()> {
    let trace = std::env::var_os("BMCP_TRACE").is_some();
    let stdin = io::stdin().lock();
    let mut out = io::stdout().lock();
    for line in stdin.lines() {
        let line = line?;
        let reply = if line.len() > MAX_LINE {
            Some(error(Value::Null, -32600, "request too large"))
        } else {
            match serde_json::from_str::<Value>(&line) {
                Ok(msg) => {
                    if trace {
                        eprintln!("bmcp: <- {}", msg["method"]);
                    }
                    handle(&msg, tools::call)
                }
                Err(_) if line.trim().is_empty() => None,
                Err(_) => Some(error(Value::Null, -32700, "parse error")),
            }
        };
        if let Some(r) = reply {
            writeln!(out, "{r}")?;
            out.flush()?;
        }
    }
    Ok(())
}

/// One message in, at most one reply out (notifications get none). `call` runs a tool.
pub fn handle(msg: &Value, call: impl Fn(&str, Value) -> Result<String, String>) -> Option<Value> {
    let id = msg.get("id")?.clone();
    let method = msg["method"].as_str().unwrap_or("");
    let params = &msg["params"];
    if let Some(v) = params["_meta"][META_VERSION].as_str() {
        if v != MODERN {
            return Some(json!({"jsonrpc": "2.0", "id": id, "error": {
                "code": -32022, "message": "Unsupported protocol version",
                "data": {"supported": [MODERN], "requested": v}}}));
        }
        if !params["_meta"][META_CAPS].is_object() {
            return Some(error(id, -32602, "missing clientCapabilities in _meta"));
        }
    }
    let result = match method {
        "server/discover" => discover(),
        "initialize" => initialize(params["protocolVersion"].as_str()),
        "ping" => json!({}),
        "tools/list" => tools::list(),
        "tools/call" => tool_result(call(
            params["name"].as_str().unwrap_or(""),
            params["arguments"].clone(),
        )),
        _ => return Some(error(id, -32601, "method not found")),
    };
    Some(json!({"jsonrpc": "2.0", "id": id, "result": complete(result)}))
}

fn discover() -> Value {
    json!({
        "supportedVersions": [MODERN],
        "capabilities": {"tools": {}},
        "instructions": tools::INSTRUCTIONS,
        "ttlMs": 3_600_000,
        "cacheScope": "public",
    })
}

fn initialize(requested: Option<&str>) -> Value {
    let version = requested
        .filter(|v| LEGACY.contains(v))
        .unwrap_or(LEGACY[0]);
    json!({
        "protocolVersion": version,
        "capabilities": {"tools": {}},
        "serverInfo": server_info(),
        "instructions": tools::INSTRUCTIONS,
    })
}

fn tool_result(r: Result<String, String>) -> Value {
    let (text, is_error) = match r {
        Ok(t) => (t, false),
        Err(e) => (e, true),
    };
    let mut v = json!({"content": [{"type": "text", "text": text}]});
    if is_error {
        v["isError"] = json!(true);
    }
    v
}

/// Modern results carry `resultType` and the server's identity; legacy clients ignore both.
fn complete(mut result: Value) -> Value {
    result["resultType"] = json!("complete");
    result["_meta"] = json!({"io.modelcontextprotocol/serverInfo": server_info()});
    result
}

fn server_info() -> Value {
    json!({"name": "bmcp", "version": env!("CARGO_PKG_VERSION")})
}

fn error(id: Value, code: i64, message: &str) -> Value {
    json!({"jsonrpc": "2.0", "id": id, "error": {"code": code, "message": message}})
}

#[cfg(test)]
mod tests {
    use super::*;

    fn no_blender(_: &str, _: Value) -> Result<String, String> {
        Err("no Blender".into())
    }

    fn modern(method: &str, params: Value) -> Value {
        let mut p = params;
        p["_meta"] = json!({META_VERSION: MODERN, META_CAPS: {}});
        handle(
            &json!({"jsonrpc":"2.0","id":1,"method":method,"params":p}),
            no_blender,
        )
        .unwrap()
    }

    #[test]
    fn discover_lists_modern_version() {
        let r = modern("server/discover", json!({}));
        assert_eq!(r["result"]["supportedVersions"], json!([MODERN]));
        assert_eq!(r["result"]["resultType"], "complete");
    }

    #[test]
    fn unsupported_version_lists_supported() {
        let msg = json!({"jsonrpc":"2.0","id":2,"method":"tools/list",
            "params":{"_meta":{META_VERSION:"1900-01-01", META_CAPS:{}}}});
        let r = handle(&msg, no_blender).unwrap();
        assert_eq!(r["error"]["code"], -32022);
        assert_eq!(r["error"]["data"]["supported"], json!([MODERN]));
    }

    #[test]
    fn modern_request_without_capabilities_is_invalid() {
        let msg = json!({"jsonrpc":"2.0","id":3,"method":"tools/list",
            "params":{"_meta":{META_VERSION: MODERN}}});
        assert_eq!(handle(&msg, no_blender).unwrap()["error"]["code"], -32602);
    }

    #[test]
    fn legacy_initialize_negotiates() {
        let msg = json!({"jsonrpc":"2.0","id":0,"method":"initialize",
            "params":{"protocolVersion":"2025-06-18","capabilities":{}}});
        let r = handle(&msg, no_blender).unwrap();
        assert_eq!(r["result"]["protocolVersion"], "2025-06-18");
        let msg = json!({"jsonrpc":"2.0","id":0,"method":"initialize",
            "params":{"protocolVersion":"2099-01-01"}});
        assert_eq!(
            handle(&msg, no_blender).unwrap()["result"]["protocolVersion"],
            LEGACY[0]
        );
    }

    #[test]
    fn notifications_get_no_reply_and_unknown_methods_an_error() {
        let n = json!({"jsonrpc":"2.0","method":"notifications/initialized"});
        assert!(handle(&n, no_blender).is_none());
        assert_eq!(modern("nope", json!({}))["error"]["code"], -32601);
    }

    #[test]
    fn tool_errors_are_results_with_is_error() {
        let r = modern("tools/call", json!({"name":"scene","arguments":{}}));
        assert_eq!(r["result"]["isError"], true);
        assert_eq!(r["result"]["content"][0]["text"], "no Blender");
    }

    /// T1/T2 budgets (docs/02): what every session pays before its first call.
    #[test]
    fn context_budgets() {
        // The whole JSON-RPC reply line, as the client receives it.
        let list = modern("tools/list", json!({})).to_string();
        eprintln!(
            "tools/list reply: {} bytes · instructions: {} bytes",
            list.len(),
            tools::INSTRUCTIONS.len()
        );
        assert!(list.len() <= 2000, "tools/list {} bytes", list.len());
        assert!(tools::INSTRUCTIONS.len() <= 400);
    }
}
