//! Private pipes only. Keep database and media work off Rune's event thread.
use serde_json::{Value, json};
use std::{
    io::{self, BufRead, BufReader, Write},
    process::{Command, Stdio},
    sync::mpsc::{self, Receiver, Sender},
    thread,
};

pub struct Bridge {
    pub requests: Sender<Value>,
    pub replies: Receiver<Value>,
}
impl Bridge {
    pub fn start(wake: rune::Waker) -> Self {
        let (requests, input) = mpsc::channel();
        let (output, replies) = mpsc::channel();
        thread::spawn(move || {
            if let Err(e) = run(input, &output, &wake) {
                let _ = output.send(json!({"error":format!("Orca engine stopped ({e}). Reopen with the Orca launcher.")}));
                wake();
            }
        });
        Self { requests, replies }
    }
}

fn run(requests: Receiver<Value>, replies: &Sender<Value>, wake: &rune::Waker) -> io::Result<()> {
    // Resolve from the installed application, never from an opened project's cwd.
    let exe = std::env::current_exe()?;
    let home = exe
        .parent()
        .ok_or_else(|| io::Error::other("missing application directory"))?;
    let relative = if cfg!(windows) {
        ".venv/Scripts/python.exe"
    } else {
        ".venv/bin/python"
    };
    let python = std::env::var_os("ORCA_PYTHON")
        .map(std::path::PathBuf::from)
        .unwrap_or_else(|| home.join(relative));
    let mut command = Command::new(&python);
    command
        .args(["-I", "-X", "utf8", "-u", "-m", "open_edit.desktop"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x08000000);
    }
    if !python.is_file() {
        return Err(io::Error::other(
            "local Python environment missing. Run the installer, then launch the installed application",
        ));
    }
    let mut child = command.spawn()?;
    let mut writer = child.stdin.take().unwrap();
    let mut reader = BufReader::new(child.stdout.take().unwrap());
    let result = (|| {
        for request in requests {
            writeln!(writer, "{request}")?;
            writer.flush()?;
            let mut line = String::new();
            if reader.read_line(&mut line)? == 0 {
                return Err(io::Error::other("engine closed the connection"));
            }
            let response = serde_json::from_str(&line)?;
            if replies.send(response).is_err() {
                break;
            }
            wake();
        }
        Ok(())
    })();
    drop(writer);
    let _ = child.wait();
    result
}
