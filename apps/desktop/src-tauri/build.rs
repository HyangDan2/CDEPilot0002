fn main() {
    // FIX-01: 앱 명령 7종을 ACL 대상으로 등록한다. 이 목록에 없는 명령은 capability가
    // 허용하지 않으므로, 셸이 추가한 명령이 조용히 전체 공개되는 일을 막는다.
    tauri_build::try_build(
        tauri_build::Attributes::new().app_manifest(tauri_build::AppManifest::new().commands(&[
            "chai_backend_info",
            "chai_backend_status",
            "chai_restart_backend",
            "chai_pick_folder",
            "chai_pick_attachment",
            "chai_save_attachment",
            "chai_open_data_dir",
        ])),
    )
    .expect("Tauri ACL 빌드 실패");
}
