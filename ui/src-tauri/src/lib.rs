//! ODTÜ Asistan masaüstü kabuğu.
//!
//! Python çekirdeği (`odtu api --watch-parent`) sidecar olarak başlatılır. Çekirdek yalnızca
//! 127.0.0.1'de rastgele bir portta, tek seferlik token'la korunan bir HTTP API açar ve ilk stdout
//! satırında `{"port": …, "token": …}` basar. Arayüz bu bilgiyi `api_info` komutuyla alır.
//! Çekirdeğin stdin'i açık tutulur: uygulama kapanınca (ya da çökünce) stdin kapanır, çekirdek de kapanır.

use std::sync::Mutex;
use std::time::Duration;

use serde::{Deserialize, Serialize};
use tauri::{Manager, RunEvent, State};
use tauri_plugin_opener::OpenerExt;
use tauri_plugin_shell::process::{CommandChild, CommandEvent};
use tauri_plugin_shell::ShellExt;
use tokio::sync::watch;

#[derive(Clone, Debug, Serialize, Deserialize)]
struct ApiInfo {
    port: u16,
    token: String,
}

#[derive(Clone, Debug)]
enum Core {
    Starting,
    Ready(ApiInfo),
    Failed(String),
}

struct CoreState {
    rx: watch::Receiver<Core>,
    child: Mutex<Option<CommandChild>>,
}

const START_TIMEOUT: Duration = Duration::from_secs(60);

#[tauri::command]
async fn api_info(state: State<'_, CoreState>) -> Result<ApiInfo, String> {
    let mut rx = state.rx.clone();
    let wait = async {
        loop {
            match &*rx.borrow_and_update() {
                Core::Ready(info) => return Ok(info.clone()),
                Core::Failed(msg) => return Err(msg.clone()),
                Core::Starting => {}
            }
            if rx.changed().await.is_err() {
                return Err("çekirdek durdu".to_string());
            }
        }
    };
    tokio::time::timeout(START_TIMEOUT, wait)
        .await
        .unwrap_or_else(|_| Err("çekirdek 60 sn içinde başlamadı".to_string()))
}

#[tauri::command]
fn open_link(app: tauri::AppHandle, url: String) -> Result<(), String> {
    // Yalnızca web bağlantıları; dosya yolu ya da başka şema açılmaz.
    if !(url.starts_with("https://") || url.starts_with("http://")) {
        return Err("yalnızca http(s) bağlantıları açılır".to_string());
    }
    app.opener().open_url(url, None::<&str>).map_err(|e| e.to_string())
}

fn start_core(app: &tauri::App) -> CoreState {
    let (tx, rx) = watch::channel(Core::Starting);
    let spawned = app
        .shell()
        .sidecar("odtu-api")
        .map_err(|e| e.to_string())
        .map(|cmd| {
            let cmd = cmd.args(["api", "--watch-parent"]);
            // `tauri dev`: ön yüz http://localhost:1430'dan gelir; çekirdek bu kökene CORS izni versin.
            if cfg!(debug_assertions) { cmd.env("BILKENT_API_DEV_ORIGIN", "1") } else { cmd }
        })
        .and_then(|cmd| cmd.spawn().map_err(|e| e.to_string()));
    let child = match spawned {
        Ok((mut events, child)) => {
            tauri::async_runtime::spawn(async move {
                let mut stderr_tail = String::new();
                while let Some(event) = events.recv().await {
                    match event {
                        CommandEvent::Stdout(line) => {
                            if matches!(*tx.borrow(), Core::Starting) {
                                let text = String::from_utf8_lossy(&line);
                                if let Ok(info) = serde_json::from_str::<ApiInfo>(text.trim()) {
                                    let _ = tx.send(Core::Ready(info));
                                }
                            }
                        }
                        CommandEvent::Stderr(line) => {
                            // Hata mesajı için yalnızca son kısım tutulur (token stderr'e yazılmaz).
                            stderr_tail.push_str(&String::from_utf8_lossy(&line));
                            if stderr_tail.len() > 2000 {
                                stderr_tail = stderr_tail.split_off(stderr_tail.len() - 2000);
                            }
                        }
                        CommandEvent::Terminated(payload) => {
                            let msg = format!("çekirdek kapandı (kod {:?}): {}", payload.code, stderr_tail.trim());
                            let _ = tx.send(Core::Failed(msg));
                            break;
                        }
                        _ => {}
                    }
                }
            });
            Some(child)
        }
        Err(e) => {
            let _ = tx.send(Core::Failed(format!("çekirdek başlatılamadı: {e}")));
            None
        }
    };
    CoreState { rx, child: Mutex::new(child) }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        .plugin(tauri_plugin_opener::init())
        .setup(|app| {
            let state = start_core(app);
            app.manage(state);
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![api_info, open_link])
        .build(tauri::generate_context!())
        .expect("Tauri uygulaması kurulamadı")
        .run(|app, event| {
            if let RunEvent::Exit = event {
                if let Some(child) = app.state::<CoreState>().child.lock().unwrap().take() {
                    let _ = child.kill();
                }
            }
        });
}
