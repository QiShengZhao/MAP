/// MAP 桌面端入口：仅作为 WebView 壳加载服务端桌面端页面（frontendDist）。
/// 认证、租户隔离、风控均由服务端 API 承担，壳层不开放任何本地特权能力。
pub fn run() {
    tauri::Builder::default()
        .run(tauri::generate_context!())
        .expect("error while running MAP Desktop");
}
