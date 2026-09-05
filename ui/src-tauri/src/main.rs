#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

#[tauri::command]
fn get_desktop_version() -> String {
    "0.6.0".to_string()
}

fn main() {
    tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![get_desktop_version])
        .run(tauri::generate_context!())
        .expect("error while running JARVIS desktop application");
}
