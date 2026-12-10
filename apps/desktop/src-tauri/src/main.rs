#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use keyring::Entry;

const KEYCHAIN_SERVICE: &str = "in.bankintel.desktop";

#[tauri::command]
fn store_session_token(account: String, token: String) -> Result<(), String> {
    let entry = Entry::new(KEYCHAIN_SERVICE, &account).map_err(|e| e.to_string())?;
    entry.set_password(&token).map_err(|e| e.to_string())
}

#[tauri::command]
fn load_session_token(account: String) -> Result<Option<String>, String> {
    let entry = Entry::new(KEYCHAIN_SERVICE, &account).map_err(|e| e.to_string())?;
    match entry.get_password() {
        Ok(tok) => Ok(Some(tok)),
        Err(keyring::Error::NoEntry) => Ok(None),
        Err(e) => Err(e.to_string()),
    }
}

#[tauri::command]
fn clear_session_token(account: String) -> Result<(), String> {
    let entry = Entry::new(KEYCHAIN_SERVICE, &account).map_err(|e| e.to_string())?;
    match entry.delete_credential() {
        Ok(()) | Err(keyring::Error::NoEntry) => Ok(()),
        Err(e) => Err(e.to_string()),
    }
}

fn main() {
    tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![
            store_session_token,
            load_session_token,
            clear_session_token
        ])
        .run(tauri::generate_context!())
        .expect("error while running BankIntel desktop application");
}
