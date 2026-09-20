use tauri::{
    utils::config::WebviewUrl,
    webview::{NewWindowResponse, Url, WebviewWindowBuilder},
};

const PRODUCTION_URL: &str = "https://www.metaflowing.com/desktop/";
const PRODUCTION_HOST: &str = "www.metaflowing.com";
const DESKTOP_PATH_PREFIX: &str = "/desktop/";
const WINDOW_TITLE: &str = "MAP 工作台";
const USER_AGENT: &str = concat!("MAP-Desktop/", env!("CARGO_PKG_VERSION"));

#[cfg(debug_assertions)]
const START_URL: &str = "http://localhost:8000/desktop/";

#[cfg(not(debug_assertions))]
const START_URL: &str = PRODUCTION_URL;

fn is_desktop_path(path: &str) -> bool {
    let lower = path.to_ascii_lowercase();
    (lower == "/desktop" || lower.starts_with(DESKTOP_PATH_PREFIX))
        && !lower.contains("\\")
        && !lower.contains("%2e")
        && !lower.contains("%5c")
        && !lower.split('/').any(|segment| matches!(segment, "." | ".."))
}

fn is_allowed_production_url(url: &Url) -> bool {
    url.scheme() == "https"
        && url.host_str() == Some(PRODUCTION_HOST)
        && url.port().is_none()
        && url.username().is_empty()
        && url.password().is_none()
        && is_desktop_path(url.path())
}

#[cfg(debug_assertions)]
fn is_allowed_development_url(url: &Url) -> bool {
    url.scheme() == "http"
        && url.host_str() == Some("localhost")
        && url.port() == Some(8000)
        && url.username().is_empty()
        && url.password().is_none()
        && is_desktop_path(url.path())
}

/// Navigation is limited to the hosted desktop route. In debug builds the
/// local dev server is also allowed; release builds have no local fallback.
fn is_allowed_navigation(url: &Url) -> bool {
    if is_allowed_production_url(url) {
        return true;
    }

    #[cfg(debug_assertions)]
    {
        is_allowed_development_url(url)
    }

    #[cfg(not(debug_assertions))]
    {
        false
    }
}

/// MAP 桌面端入口：仅作为 WebView 壳加载服务端桌面端页面。
/// 认证、租户隔离、风控均由服务端 API 承担，壳层不开放任何本地特权能力。
pub fn run() {
    tauri::Builder::default()
        .setup(|app| {
            WebviewWindowBuilder::new(
                app,
                "main",
                WebviewUrl::External(
                    START_URL
                        .parse()
                        .expect("MAP Desktop start URL must be a valid absolute URL"),
                ),
            )
            .title(WINDOW_TITLE)
            .inner_size(1280.0, 800.0)
            .min_inner_size(960.0, 600.0)
            .user_agent(USER_AGENT)
            .on_navigation(is_allowed_navigation)
            .on_new_window(|_url, _features| NewWindowResponse::Deny)
            .build()?;

            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("error while running MAP Desktop");
}

#[cfg(test)]
mod tests {
    use super::*;

    fn url(value: &str) -> Url {
        value.parse().expect("test URL must be valid")
    }

    #[test]
    fn production_navigation_is_limited_to_desktop_route() {
        for value in [
            PRODUCTION_URL,
            "https://www.metaflowing.com/desktop/#/usage",
            "https://www.metaflowing.com/desktop/assets/app.js?v=1",
        ] {
            assert!(is_allowed_navigation(&url(value)), "expected allowed: {value}");
        }

        for value in [
            "http://www.metaflowing.com/desktop/",
            "https://metaflowing.com/desktop/",
            "https://www.metaflowing.com.evil.example/desktop/",
            "https://www.metaflowing.com/admin",
            "https://www.metaflowing.com/desktop.evil/",
            "https://www.metaflowing.com/desktop/../admin",
            "https://www.metaflowing.com/desktop/%2e%2e/admin",
            "https://user@www.metaflowing.com/desktop/",
            "https://www.metaflowing.com:443/desktop/",
            "file:///desktop/",
            "javascript:alert(1)",
        ] {
            assert!(!is_allowed_navigation(&url(value)), "expected denied: {value}");
        }
    }

    #[cfg(debug_assertions)]
    #[test]
    fn development_navigation_requires_localhost_port_and_route() {
        assert!(is_allowed_navigation(&url(
            "http://localhost:8000/desktop/"
        )));
        assert!(!is_allowed_navigation(&url(
            "http://localhost:8001/desktop/"
        )));
        assert!(!is_allowed_navigation(&url("http://127.0.0.1:8000/desktop/")));
        assert!(!is_allowed_navigation(&url("http://localhost:8000/")));
    }

    #[test]
    fn release_start_url_is_the_production_origin() {
        #[cfg(not(debug_assertions))]
        assert_eq!(START_URL, PRODUCTION_URL);

        #[cfg(debug_assertions)]
        assert_eq!(START_URL, "http://localhost:8000/desktop/");
    }
}
