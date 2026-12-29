use std::{env, path::PathBuf, process::Command};

fn mac_sdk_path(args: &[&str]) -> PathBuf {
    let output = Command::new("xcrun")
        .args(["--sdk", "macosx"])
        .args(args)
        .output()
        .expect("Xcode command line tools required");
    assert!(
        output.status.success(),
        "Cannot locate the macOS SDK or Swift compiler"
    );
    PathBuf::from(
        String::from_utf8(output.stdout)
            .expect("Invalid SDK path")
            .trim(),
    )
}

fn compile_capture_bridge() {
    let arch = match env::var("CARGO_CFG_TARGET_ARCH").unwrap().as_str() {
        "aarch64" => "arm64",
        "x86_64" => "x86_64",
        _ => panic!("Unsupported macOS architecture"),
    };
    let sdk = mac_sdk_path(&["--show-sdk-path"]);
    let compiler = mac_sdk_path(&["--find", "swiftc"]);
    let tools = compiler.parent().unwrap().parent().unwrap();
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    let source = "../native/PCPWindow.swift";
    let local_picker = "../native/PCPSourcePicker.swift";
    println!("cargo:rerun-if-changed={source}");
    println!("cargo:rerun-if-changed={local_picker}");
    println!("cargo:rerun-if-env-changed=DEVELOPER_DIR");
    println!("cargo:rerun-if-env-changed=SDKROOT");
    let status = Command::new("xcrun")
        .args([
            "--sdk",
            "macosx",
            "swiftc",
            "-emit-library",
            "-static",
            "-parse-as-library",
            "-O",
        ])
        .args(["-module-name", "FreebotterCapture", "-target"])
        .arg(format!("{arch}-apple-macos12.0"))
        .arg("-sdk")
        .arg(&sdk)
        .arg(source)
        .arg(local_picker)
        .arg("-o")
        .arg(out.join("libFreebotterCapture.a"))
        .status()
        .expect("Cannot run the Swift compiler");
    assert!(
        status.success(),
        "Freebotter capture bridge failed to compile"
    );

    // The Rust linker needs both the system Swift stubs and the compiler's
    // compatibility archives. Runtime loading uses only macOS's system path.
    for path in [
        out,
        sdk.join("usr/lib/swift"),
        tools.join("lib/swift/macosx"),
    ] {
        println!("cargo:rustc-link-search=native={}", path.display());
    }
    println!("cargo:rustc-link-lib=static=FreebotterCapture");
    println!("cargo:rustc-link-arg=-Wl,-rpath,/usr/lib/swift");
    for framework in [
        "AppKit",
        "Foundation",
        "CoreMedia",
        "CoreVideo",
        "CoreImage",
    ] {
        println!("cargo:rustc-link-lib=framework={framework}");
    }
    // ScreenCaptureKit is absent on 12.0. Swift guards its picker on macOS 14+.
    println!("cargo:rustc-link-arg=-Wl,-weak_framework,ScreenCaptureKit");
}

fn main() {
    if env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("macos") {
        compile_capture_bridge();
    }
    let manifest = tauri_build::AppManifest::new().commands(&[
        "desktop",
        "pick_files",
        "pick_folders",
        "pick_folder",
        "copy_text",
        "project_drop_target",
        "set_quick_shortcut",
        "system_locale",
        "set_ui_language",
        "app_version",
        "license_text",
        "relay_terms",
        "open_policy",
        "open_github",
    ]);
    tauri_build::try_build(tauri_build::Attributes::new().app_manifest(manifest))
        .expect("Freebotter build configuration is invalid");
}
