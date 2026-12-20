use bmcp::bridge::Client;
use bmcp::headless;
use serde_json::Value;
use std::path::PathBuf;
use std::process::ExitCode;

const USAGE: &str =
    "usage: bmcp <op> ['<json args>'] | bmcp headless [--blender EXE] [--addon DIR] [file.blend]";

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let result = match args.first().map(String::as_str) {
        None | Some("-h" | "--help") => Err(USAGE.to_string()),
        Some("headless") => run_headless(&args[1..]),
        Some(op) => call(op, args.get(1).map(String::as_str)),
    };
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("bmcp: {e}");
            ExitCode::FAILURE
        }
    }
}

fn call(op: &str, json: Option<&str>) -> Result<(), String> {
    let args: Value = match json {
        Some(j) => serde_json::from_str(j).map_err(|e| format!("args: {e}"))?,
        None => Value::Object(Default::default()),
    };
    let out = Client::connect_default()?.call(op, args)?;
    println!("{out}");
    Ok(())
}

fn run_headless(args: &[String]) -> Result<(), String> {
    let mut blender = std::env::var_os("BLENDER_EXE").map(PathBuf::from);
    let mut addon = std::env::var_os("BMCP_ADDON_PARENT").map(PathBuf::from);
    let mut blend = None;
    let mut it = args.iter();
    while let Some(a) = it.next() {
        let mut value = || {
            it.next()
                .map(PathBuf::from)
                .ok_or(format!("{a} needs a value"))
        };
        match a.as_str() {
            "--blender" => blender = Some(value()?),
            "--addon" => addon = Some(value()?),
            f if f.starts_with('-') => return Err(format!("unknown option {f}\n{USAGE}")),
            f if blend.is_none() => blend = Some(PathBuf::from(f)),
            f => return Err(format!("unexpected argument {f}\n{USAGE}")),
        }
    }
    let blender = blender.ok_or("Blender not found: pass --blender or set BLENDER_EXE")?;
    let addon = addon.ok_or("add-on not found: pass --addon (folder containing bmcp/)")?;
    let status = headless::command(&blender, &addon, blend.as_deref())
        .status()
        .map_err(|e| format!("{}: {e}", blender.display()))?;
    status
        .success()
        .then_some(())
        .ok_or_else(|| format!("Blender exited with {status}"))
}
