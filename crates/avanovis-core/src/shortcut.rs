//! Cross-platform global shortcut parser/formatter and GNOME gsettings array helpers.

pub const MOD_ALT: u32 = 0x0001;
pub const MOD_CONTROL: u32 = 0x0002;
pub const MOD_SHIFT: u32 = 0x0004;
pub const MOD_WIN: u32 = 0x0008;
pub const MOD_NOREPEAT: u32 = 0x4000;

fn special_vk(key: &str) -> Option<u32> {
    match key {
        "space" => Some(0x20),
        "return" | "enter" => Some(0x0D),
        "tab" => Some(0x09),
        "escape" | "esc" => Some(0x1B),
        "backspace" => Some(0x08),
        "delete" => Some(0x2E),
        "insert" => Some(0x2D),
        "home" => Some(0x24),
        "end" => Some(0x23),
        "page_up" | "pageup" => Some(0x21),
        "page_down" | "pagedown" => Some(0x22),
        "left" => Some(0x25),
        "up" => Some(0x26),
        "right" => Some(0x27),
        "down" => Some(0x28),
        other => {
            if let Some(rest) = other.strip_prefix('f') {
                if let Ok(n) = rest.parse::<u32>() {
                    if (1..=24).contains(&n) {
                        return Some(0x6F + n);
                    }
                }
            }
            None
        }
    }
}

/// Parse accelerator like `<Super><Alt>r` or `<Control><Shift>space` into Win32 `(mods, vk)`.
pub fn parse_shortcut_win(accel: &str) -> Option<(u32, u32)> {
    let text = accel.trim();
    if text.is_empty() {
        return None;
    }
    let lower = text.to_ascii_lowercase();
    let mut mods = 0_u32;
    for (tag, flag) in [
        ("<primary>", MOD_CONTROL),
        ("<control>", MOD_CONTROL),
        ("<ctrl>", MOD_CONTROL),
        ("<alt>", MOD_ALT),
        ("<shift>", MOD_SHIFT),
        ("<super>", MOD_WIN),
        ("<meta>", MOD_WIN),
        ("<win>", MOD_WIN),
    ] {
        if lower.contains(tag) {
            mods |= flag;
        }
    }
    let mut key = text.to_string();
    while let (Some(start), Some(rel_end)) = (key.find('<'), key.find('<').and_then(|s| key[s..].find('>'))) {
        let end = start + rel_end;
        key.replace_range(start..=end, "");
    }
    let key = key.trim().to_ascii_lowercase();
    if key.is_empty() {
        return None;
    }
    let vk = if let Some(svk) = special_vk(&key) {
        svk
    } else if key.len() == 1 {
        let b = key.as_bytes()[0];
        if b.is_ascii_lowercase() {
            b.to_ascii_uppercase() as u32
        } else if b.is_ascii_digit() {
            b as u32
        } else {
            return None;
        }
    } else {
        return None;
    };
    Some((mods | MOD_NOREPEAT, vk))
}

/// Convert `<Super><Alt>r` to Tauri/global-hotkey string format (`Super+Alt+R`).
pub fn format_shortcut_tauri(accel: &str) -> Option<String> {
    let text = accel.trim();
    if text.is_empty() {
        return None;
    }
    let lower = text.to_ascii_lowercase();
    let mut parts = Vec::new();
    if lower.contains("<primary>") || lower.contains("<control>") || lower.contains("<ctrl>") {
        parts.push("Ctrl".to_string());
    }
    if lower.contains("<super>") || lower.contains("<meta>") || lower.contains("<win>") {
        parts.push("Super".to_string());
    }
    if lower.contains("<alt>") {
        parts.push("Alt".to_string());
    }
    if lower.contains("<shift>") {
        parts.push("Shift".to_string());
    }
    let mut key = text.to_string();
    while let (Some(start), Some(rel_end)) = (key.find('<'), key.find('<').and_then(|s| key[s..].find('>'))) {
        let end = start + rel_end;
        key.replace_range(start..=end, "");
    }
    let key = key.trim();
    if key.is_empty() {
        return None;
    }
    let formatted_key = if key.len() == 1 {
        key.to_ascii_uppercase()
    } else if key.eq_ignore_ascii_case("space") {
        "Space".to_string()
    } else if key.eq_ignore_ascii_case("return") || key.eq_ignore_ascii_case("enter") {
        "Enter".to_string()
    } else if key.eq_ignore_ascii_case("escape") || key.eq_ignore_ascii_case("esc") {
        "Escape".to_string()
    } else {
        let mut chars = key.chars();
        match chars.next() {
            Some(first) => first.to_ascii_uppercase().to_string() + &chars.as_str().to_ascii_lowercase(),
            None => return None,
        }
    };
    parts.push(formatted_key);
    Some(parts.join("+"))
}

/// Human-friendly display label (uses `Win` on Windows, `Super` on Linux).
pub fn format_shortcut_display(accel: &str, is_windows: bool) -> String {
    if accel.trim().is_empty() {
        return "تنظیم نشده".to_string();
    }
    let mut text = accel.to_string();
    let super_label = if is_windows { "Win + " } else { "Super + " };
    for (old, new) in [
        ("<Primary>", "Ctrl + "),
        ("<Control>", "Ctrl + "),
        ("<Ctrl>", "Ctrl + "),
        ("<Super>", super_label),
        ("<Meta>", super_label),
        ("<Win>", "Win + "),
        ("<Alt>", "Alt + "),
        ("<Shift>", "Shift + "),
    ] {
        text = text.replace(old, new);
    }
    let mut parts: Vec<String> = text
        .split('+')
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .collect();
    if let Some(last) = parts.last_mut() {
        if last.len() == 1 {
            *last = last.to_ascii_uppercase();
        } else if last.eq_ignore_ascii_case("space") {
            *last = "Space".to_string();
        } else {
            let mut chars = last.chars();
            if let Some(c) = chars.next() {
                *last = c.to_ascii_uppercase().to_string() + chars.as_str();
            }
        }
    }
    parts.join(" + ")
}

/// Parse gsettings string array output (e.g. `['a', 'b']` or `@as []`).
pub fn parse_gsettings_array(raw: &str) -> Vec<String> {
    let mut text = raw.trim();
    if text.is_empty() || text.starts_with("@as []") {
        return Vec::new();
    }
    if let Some(stripped) = text.strip_prefix("@as ") {
        text = stripped.trim();
    }
    if !(text.starts_with('[') && text.ends_with(']')) {
        return Vec::new();
    }
    let inner = text[1..text.len() - 1].trim();
    if inner.is_empty() {
        return Vec::new();
    }
    let mut items = Vec::new();
    let mut current = String::new();
    let mut quote: Option<char> = None;
    let mut escaped = false;
    for ch in inner.chars() {
        if escaped {
            current.push(ch);
            escaped = false;
            continue;
        }
        match quote {
            Some(q) => {
                if ch == '\\' {
                    escaped = true;
                } else if ch == q {
                    items.push(std::mem::take(&mut current));
                    quote = None;
                } else {
                    current.push(ch);
                }
            }
            None => {
                if ch == '\'' || ch == '"' {
                    quote = Some(ch);
                }
            }
        }
    }
    items
}

pub fn format_gsettings_array(items: &[String]) -> String {
    if items.is_empty() {
        return "@as []".to_string();
    }
    let quoted: Vec<String> = items
        .iter()
        .map(|s| format!("'{}'", s.replace('\\', "\\\\").replace('\'', "\\'")))
        .collect();
    format!("[{}]", quoted.join(", "))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shortcut_parsing_and_formatting() {
        assert_eq!(
            parse_shortcut_win("<Super><Alt>r"),
            Some((MOD_WIN | MOD_ALT | MOD_NOREPEAT, b'R' as u32))
        );
        assert_eq!(
            parse_shortcut_win("<Control><Shift>space"),
            Some((MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, 0x20))
        );
        assert_eq!(parse_shortcut_win("<Alt>"), None);
        assert_eq!(format_shortcut_display("<Super><Alt>r", false), "Super + Alt + R");
        assert_eq!(format_shortcut_display("<Super><Alt>r", true), "Win + Alt + R");
        assert_eq!(
            format_shortcut_display("<Control><Shift>space", false),
            "Ctrl + Shift + Space"
        );
        assert_eq!(format_shortcut_tauri("<Super><Alt>r"), Some("Super+Alt+R".to_string()));
        assert_eq!(
            format_shortcut_tauri("<Control><Shift>space"),
            Some("Ctrl+Shift+Space".to_string())
        );
    }

    #[test]
    fn gsettings_array_roundtrip_preserves_existing() {
        let raw = "['/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/parsover/']";
        let mut parsed = parse_gsettings_array(raw);
        parsed.push("/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/avanovis/".to_string());
        let formatted = format_gsettings_array(&parsed);
        assert!(formatted.contains("parsover"));
        assert!(formatted.contains("avanovis"));
        assert!(parse_gsettings_array("@as []").is_empty());
        assert_eq!(format_gsettings_array(&[]), "@as []");
    }
}
