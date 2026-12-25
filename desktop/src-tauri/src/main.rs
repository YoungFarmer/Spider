#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::net::TcpStream;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use std::thread;
use std::time::{Duration, Instant};

use tauri::menu::{Menu, MenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{Manager, RunEvent, Url, WindowEvent};

const API_HOST: &str = "127.0.0.1";
const API_PORT: u16 = 9999;
const PROXY_PORT: u16 = 8888;

struct DaemonState {
    child: Mutex<Option<Child>>,
}

fn api_is_ready() -> bool {
    TcpStream::connect((API_HOST, API_PORT)).is_ok()
}

fn find_project_venv_python() -> Option<PathBuf> {
    if let Ok(dir) = std::env::var("SPIDER_PROJECT_DIR") {
        let p = PathBuf::from(dir).join(".venv/bin/python");
        if p.exists() {
            return Some(p);
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        let mut cur = exe.parent().map(|p| p.to_path_buf());
        for _ in 0..16 {
            if let Some(dir) = cur {
                let candidate = dir.join(".venv/bin/python");
                if candidate.exists() {
                    return Some(candidate);
                }
                cur = dir.parent().map(|p| p.to_path_buf());
            } else {
                break;
            }
        }
    }
    if let Ok(cwd) = std::env::current_dir() {
        for base in [cwd.clone(), cwd.parent().unwrap_or(&cwd).to_path_buf()] {
            let candidate = base.join(".venv/bin/python");
            if candidate.exists() {
                return Some(candidate);
            }
        }
    }
    None
}

fn spawn_cmd(program: impl AsRef<std::ffi::OsStr>, args: &[&str]) -> Option<Child> {
    let mut cmd = Command::new(program);
    cmd.args(args)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    cmd.spawn().ok()
}

fn spawn_daemon() -> Option<Child> {
    let port_s = PROXY_PORT.to_string();
    let api_s = API_PORT.to_string();
    let daemon_args = ["--listen-host", "0.0.0.0", "--port", &port_s, "--api-port", &api_s];

    // 1. Packaged Tauri sidecar next to executable (for standalone release builds)
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            let sidecar_name = if cfg!(target_os = "windows") {
                "spider-daemon.exe"
            } else {
                "spider-daemon"
            };
            let sidecar = dir.join(sidecar_name);
            if sidecar.exists() {
                if let Some(c) = spawn_cmd(sidecar, &daemon_args) {
                    return Some(c);
                }
            }
        }
    }

    // 2. Local project .venv Python (dev fallback)
    if let Some(py) = find_project_venv_python() {
        let mut args = vec!["-m", "spider.daemon.main"];
        args.extend_from_slice(&daemon_args);
        if let Some(c) = spawn_cmd(py, &args) {
            return Some(c);
        }
    }

    // 3. Fallback to global `spider` CLI on PATH
    spawn_cmd(
        "spider",
        &[
            "start",
            "--foreground",
            "--listen-host",
            "0.0.0.0",
            "--port",
            &port_s,
            "--ui-port",
            &api_s,
        ],
    )
}

fn cleanup(state: &DaemonState) {
    if let Ok(mut guard) = state.child.lock() {
        if let Some(mut child) = guard.take() {
            let _ = child.kill();
            let _ = child.wait();
        }
    }
    // Safety net on macOS: ensure system proxy is turned off when quitting Spider Desktop
    #[cfg(target_os = "macos")]
    {
        if let Ok(out) = Command::new("networksetup")
            .arg("-listallnetworkservices")
            .output()
        {
            let text = String::from_utf8_lossy(&out.stdout);
            for line in text.lines().skip(1) {
                let svc = line.trim();
                if svc.is_empty() || svc.starts_with('*') {
                    continue;
                }
                let _ = Command::new("networksetup")
                    .args(["-setwebproxystate", svc, "off"])
                    .status();
                let _ = Command::new("networksetup")
                    .args(["-setsecurewebproxystate", svc, "off"])
                    .status();
            }
        }
    }
}

fn show_main(app: &tauri::AppHandle) {
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.show();
        let _ = win.unminimize();
        let _ = win.set_focus();
    }
}

fn main() {
    let app = tauri::Builder::default()
        .manage(DaemonState {
            child: Mutex::new(None),
        })
        .setup(|app| {
            // Start Spider daemon if not already running
            if !api_is_ready() {
                if let Some(child) = spawn_daemon() {
                    if let Ok(mut guard) = app.state::<DaemonState>().child.lock() {
                        *guard = Some(child);
                    }
                }
            }

            // System tray menu
            let open_i = MenuItem::with_id(app, "open", "Open Spider", true, None::<&str>)?;
            let quit_i = MenuItem::with_id(app, "quit", "Quit Spider", true, None::<&str>)?;
            let menu = Menu::with_items(app, &[&open_i, &quit_i])?;

            let mut tray_builder = TrayIconBuilder::new()
                .menu(&menu)
                .tooltip("Spider — Proxy :8888 / UI :9999")
                .on_menu_event(|app, event| match event.id.as_ref() {
                    "open" => show_main(app),
                    "quit" => {
                        cleanup(&app.state::<DaemonState>());
                        app.exit(0);
                    }
                    _ => {}
                })
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    } = event
                    {
                        show_main(tray.app_handle());
                    }
                });
            if let Some(icon) = app.default_window_icon() {
                tray_builder = tray_builder.icon(icon.clone());
            }
            let _tray = tray_builder.build(app)?;

            // Wait until Spider control server is ready, then navigate main window to Web UI
            let handle = app.handle().clone();
            thread::spawn(move || {
                let deadline = Instant::now() + Duration::from_secs(15);
                while Instant::now() < deadline {
                    if api_is_ready() {
                        break;
                    }
                    thread::sleep(Duration::from_millis(150));
                }
                if let Some(win) = handle.get_webview_window("main") {
                    if let Ok(url) = Url::parse(&format!("http://{API_HOST}:{API_PORT}/")) {
                        let _ = win.navigate(url);
                    }
                }
            });

            Ok(())
        })
        .on_window_event(|window, event| {
            // Hide to tray instead of quitting when clicking the close button
            if let WindowEvent::CloseRequested { api, .. } = event {
                let _ = window.hide();
                api.prevent_close();
            }
        })
        .build(tauri::generate_context!())
        .expect("error while building Spider Desktop");

    app.run(|app_handle, event| {
        if let RunEvent::ExitRequested { .. } | RunEvent::Exit = event {
            cleanup(&app_handle.state::<DaemonState>());
        }
    });
}
