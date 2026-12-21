//! Isolation for the terminal and Python commands the agent runs on this computer (docs/SANDBOX.md).
//!
//! The server sends the user's policy with every `exec` and `run_code` job (`sandbox` in the job's arguments,
//! apps/api/app/desktop/prefs.py). Backends:
//! - `os` on a Mac: the system's own sandbox (`sandbox-exec`, "seatbelt"). Writes only to granted folders, the
//!   working folder, temp and package caches; secrets (SSH and cloud keys, keychains, browser and mail data,
//!   Lumio's own data) can't be read; the network can be switched off; CPU time can be capped.
//! - `docker`: a throwaway container with the working folder and granted folders mounted, memory, CPU and network
//!   limits. Only when Docker is running here.
//! - `auto`: `os` on a Mac, `docker` elsewhere when it's running, else unsandboxed as before (and the app doesn't
//!   report `sandbox`, so website chats stay on the cloud computer).
//! - `none`: run as before.
//! Every backend passes only the listed environment variables (never ones that look like secrets).

use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use serde_json::{json, Value};

pub const DEFAULT_ENV: &[&str] = &["PATH", "HOME", "TERM", "LANG", "LC_ALL", "LC_CTYPE", "USER", "SHELL", "TMPDIR"];
const SECRET_WORDS: &[&str] = &["KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL", "SESSION", "COOKIE"];
const SECRET_PREFIXES: &[&str] = &["AWS_", "GH_", "GITHUB_", "LD_", "DYLD_"];

#[derive(Clone, Debug, PartialEq)]
pub struct Policy {
    pub enabled: bool,
    pub backend: String,
    pub network: bool,
    pub memory_mb: Option<u64>,
    pub cpu_cores: Option<u64>,
    pub cpu_seconds: Option<u64>,
    pub image: String,
    pub env: Vec<String>,
}

impl Policy {
    /// No sandbox: what older servers (which send no policy) and `none` get.
    pub fn off() -> Self {
        Policy {
            enabled: false,
            backend: "none".into(),
            network: true,
            memory_mb: None,
            cpu_cores: None,
            cpu_seconds: None,
            image: "python:3.12-slim".into(),
            env: DEFAULT_ENV.iter().map(|s| s.to_string()).collect(),
        }
    }

    pub fn from_args(args: &Value) -> Self {
        let Some(raw) = args.get("sandbox").and_then(Value::as_object) else {
            return Policy::off();
        };
        let mut p = Policy::off();
        p.enabled = raw.get("enabled").and_then(Value::as_bool).unwrap_or(true);
        p.backend = match raw.get("backend").and_then(Value::as_str) {
            Some(b @ ("auto" | "os" | "docker" | "none")) => b.to_string(),
            _ => "auto".into(),
        };
        if !p.enabled || p.backend == "none" {
            return Policy::off();
        }
        p.network = raw.get("network").and_then(Value::as_bool).unwrap_or(true);
        p.memory_mb = raw.get("memory_mb").and_then(Value::as_u64).map(|v| v.clamp(64, 65_536));
        p.cpu_cores = raw.get("cpu_cores").and_then(Value::as_u64).map(|v| v.clamp(1, 64));
        p.cpu_seconds = raw.get("cpu_seconds").and_then(Value::as_u64).map(|v| v.clamp(1, 3600));
        if let Some(image) = raw.get("image").and_then(Value::as_str) {
            if valid_image(image) {
                p.image = image.to_string();
            }
        }
        if let Some(list) = raw.get("env").and_then(Value::as_array) {
            p.env = list.iter().filter_map(Value::as_str).filter(|n| allowed_env(n)).map(String::from).take(40).collect();
        }
        p
    }
}

fn valid_image(image: &str) -> bool {
    !image.is_empty()
        && image.len() <= 200
        && image.chars().all(|c| c.is_ascii_alphanumeric() || "._/-:@".contains(c))
        && !image.starts_with('-')
}

/// A name this app will forward: a plain variable name that doesn't look like it carries a secret.
pub fn allowed_env(name: &str) -> bool {
    let ok_chars = !name.is_empty()
        && name.len() <= 64
        && name.chars().all(|c| c.is_ascii_alphanumeric() || c == '_')
        && !name.chars().next().map(|c| c.is_ascii_digit()).unwrap_or(true);
    let upper = name.to_ascii_uppercase();
    ok_chars
        && !SECRET_WORDS.iter().any(|w| upper.contains(w))
        && !SECRET_PREFIXES.iter().any(|p| upper.starts_with(p))
}

/// The backend this computer would use for `policy`, or why it can't isolate.
pub fn resolve(policy: &Policy) -> Result<&'static str, String> {
    if !policy.enabled {
        return Ok("none");
    }
    match policy.backend.as_str() {
        "docker" => {
            if docker_available() {
                Ok("docker")
            } else {
                Err("The sandbox is set to Docker, but Docker isn't running on this computer. Start Docker, or pick \
                     another sandbox in Lumio's Sandbox settings."
                    .into())
            }
        }
        "os" => {
            if cfg!(target_os = "macos") {
                Ok("seatbelt")
            } else {
                Err("This computer has no built-in sandbox Lumio can use. Choose Docker (with Docker running) or Auto \
                     in Lumio's Sandbox settings."
                    .into())
            }
        }
        _ => {
            if cfg!(target_os = "macos") {
                Ok("seatbelt")
            } else if docker_available() {
                Ok("docker")
            } else {
                // Nothing here can isolate (Windows without Docker). Run as before rather than break the desktop app;
                // the app doesn't report `sandbox`, so website chats don't move to this computer.
                Ok("none")
            }
        }
    }
}

/// What this app tells the server it can do (added to `X-Lumio-Features`).
pub fn features() -> Vec<&'static str> {
    let mut out = Vec::new();
    let docker = docker_available();
    if cfg!(target_os = "macos") {
        out.extend(["sandbox", "sandbox-seatbelt"]);
    } else if docker {
        out.push("sandbox");
    }
    if docker {
        out.push("docker");
    }
    out
}

static DOCKER: Mutex<Option<(Instant, bool)>> = Mutex::new(None);

/// Whether Docker answers here. Checked at most once a minute.
pub fn docker_available() -> bool {
    if let Ok(guard) = DOCKER.lock() {
        if let Some((at, ok)) = *guard {
            if at.elapsed() < Duration::from_secs(60) {
                return ok;
            }
        }
    }
    let ok = docker_answers();
    if let Ok(mut guard) = DOCKER.lock() {
        *guard = Some((Instant::now(), ok));
    }
    ok
}

fn docker_answers() -> bool {
    let mut child = match std::process::Command::new("docker")
        .args(["info", "--format", "{{.ServerVersion}}"])
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .spawn()
    {
        Ok(child) => child,
        Err(_) => return false,
    };
    let deadline = Instant::now() + Duration::from_secs(4);
    loop {
        match child.try_wait() {
            Ok(Some(status)) => return status.success(),
            Ok(None) if Instant::now() < deadline => std::thread::sleep(Duration::from_millis(100)),
            _ => {
                let _ = child.kill();
                let _ = child.wait();
                return false;
            }
        }
    }
}

/// How to start one sandboxed command.
pub struct Launch {
    pub program: String,
    pub args: Vec<String>,
    /// Some(vars): start with an empty environment and set only these.
    pub env: Option<Vec<(String, String)>>,
    pub backend: &'static str,
}

/// Where the command may write and what it may read, besides the defaults.
pub struct Paths<'a> {
    pub dir: &'a Path,
    pub granted: Vec<PathBuf>,
    /// Files the command must read even though they sit in Lumio's own (otherwise unreadable) data folder.
    pub scripts: Vec<PathBuf>,
    pub data_dir: PathBuf,
    pub home: Option<PathBuf>,
}

/// Wrap a shell command line for `policy`. `Ok(None)`: no sandbox, run it as before.
pub fn launch(policy: &Policy, command: &str, paths: &Paths) -> Result<Option<Launch>, String> {
    let backend = resolve(policy)?;
    let command = match policy.cpu_seconds {
        Some(secs) if backend != "none" && !cfg!(windows) => format!("ulimit -t {secs} 2>/dev/null; {command}"),
        _ => command.to_string(),
    };
    match backend {
        "none" => Ok(None),
        "seatbelt" => Ok(Some(Launch {
            program: "/usr/bin/sandbox-exec".into(),
            args: vec!["-p".into(), seatbelt_profile(policy, paths), "bash".into(), "-lc".into(), command],
            env: Some(host_env(policy)),
            backend: "seatbelt",
        })),
        _ => Ok(Some(docker_launch(policy, &command, paths))),
    }
}

fn host_env(policy: &Policy) -> Vec<(String, String)> {
    policy
        .env
        .iter()
        .filter(|name| allowed_env(name))
        .filter_map(|name| std::env::var(name).ok().map(|value| (name.clone(), value)))
        .collect()
}

fn real(path: &Path) -> PathBuf {
    std::fs::canonicalize(path).unwrap_or_else(|_| path.to_path_buf())
}

fn quote(path: &Path) -> String {
    let text = path.to_string_lossy().replace('\\', "\\\\").replace('"', "\\\"");
    format!("\"{text}\"")
}

/// Secrets a command never needs, under the home folder.
const SECRET_HOME_PATHS: &[&str] = &[
    ".ssh",
    ".aws",
    ".gnupg",
    ".azure",
    ".kube",
    ".docker",
    ".config/gcloud",
    ".config/gh",
    ".netrc",
    ".git-credentials",
    ".npmrc",
    ".pypirc",
    "Library/Keychains",
    "Library/Cookies",
    "Library/Mail",
    "Library/Messages",
    "Library/Safari",
    "Library/Application Support/Google/Chrome",
    "Library/Application Support/Firefox",
    "Library/Application Support/Microsoft Edge",
    "Library/Application Support/BraveSoftware",
    "Library/Application Support/Arc",
    "Library/Application Support/1Password",
    "Library/Application Support/com.apple.TCC",
];

/// Writable caches, so package managers work.
const CACHE_HOME_PATHS: &[&str] = &[".cache", ".npm", ".yarn", ".pnpm-store", "Library/Caches", "Library/pnpm"];

pub fn seatbelt_profile(policy: &Policy, paths: &Paths) -> String {
    // Later rules win in a seatbelt profile, so the order matters.
    let mut p = String::from("(version 1)\n(allow default)\n");
    // 1. Writing: only the working folder, granted folders, temp, package caches and terminal devices.
    p.push_str("(deny file-write*)\n");
    let mut writable: Vec<PathBuf> = vec![paths.dir.to_path_buf()];
    writable.extend(paths.granted.iter().cloned());
    writable.extend(["/private/tmp", "/private/var/folders"].iter().map(PathBuf::from));
    if let Ok(tmp) = std::env::var("TMPDIR") {
        writable.push(PathBuf::from(tmp));
    }
    if let Some(home) = &paths.home {
        writable.extend(CACHE_HOME_PATHS.iter().map(|rel| home.join(rel)));
    }
    let allow: Vec<String> = writable.iter().map(|w| format!("(subpath {})", quote(&real(w)))).collect();
    p.push_str(&format!("(allow file-write* {})\n", allow.join(" ")));
    p.push_str("(allow file-write* (literal \"/dev/null\") (literal \"/dev/zero\") (literal \"/dev/tty\") (regex #\"^/dev/fd/\") (regex #\"^/dev/ttys\"))\n");
    // 2. Secrets and Lumio's own data (its browser profile and sign-in) can't be read or written, even inside a
    //    granted folder such as the whole home folder.
    let mut secret: Vec<PathBuf> = Vec::new();
    if let Some(home) = &paths.home {
        secret.extend(SECRET_HOME_PATHS.iter().map(|rel| home.join(rel)));
    }
    secret.push(paths.data_dir.clone());
    let deny: Vec<String> = secret.iter().map(|s| format!("(subpath {})", quote(&real(s)))).collect();
    p.push_str(&format!("(deny file-read* file-write* {})\n", deny.join(" ")));
    // 3. Except the script files this app wrote there for this run, and folders the user granted inside it.
    let data = real(&paths.data_dir);
    let inside: Vec<String> = paths
        .granted
        .iter()
        .map(|g| real(g))
        .filter(|g| g.starts_with(&data) && g != &data)
        .map(|g| format!("(subpath {})", quote(&g)))
        .collect();
    if !inside.is_empty() {
        p.push_str(&format!("(allow file-read* file-write* {})\n", inside.join(" ")));
    }
    let scripts: Vec<String> = paths.scripts.iter().map(|s| format!("(literal {})", quote(&real(s)))).collect();
    if !scripts.is_empty() {
        p.push_str(&format!("(allow file-read* {})\n", scripts.join(" ")));
    }
    if !policy.network {
        p.push_str("(deny network*)\n(allow network* (remote unix-socket))\n");
    }
    p
}

/// Where a folder on this computer appears inside the container: the same path on Mac and Linux; on Windows
/// `C:\\Users\\me` becomes `/host/c/Users/me`, since a container path can't hold a drive letter.
pub fn container_path(path: &Path) -> String {
    let text = path.to_string_lossy().to_string();
    if !cfg!(windows) {
        return text;
    }
    let text = text.trim_start_matches(r"\\?\").replace('\\', "/");
    match text.split_once(':') {
        Some((drive, rest)) if drive.len() == 1 => format!("/host/{}{}", drive.to_ascii_lowercase(), rest),
        _ => format!("/host/{}", text.trim_start_matches('/')),
    }
}

fn docker_launch(policy: &Policy, command: &str, paths: &Paths) -> Launch {
    let mut args: Vec<String> = vec!["run".into(), "--rm".into(), "-i".into()];
    args.extend(["--network".into(), if policy.network { "bridge".into() } else { "none".into() }]);
    if let Some(mb) = policy.memory_mb {
        args.extend(["--memory".into(), format!("{mb}m")]);
    }
    if let Some(cores) = policy.cpu_cores {
        args.extend(["--cpus".into(), cores.to_string()]);
    }
    args.extend(["--pids-limit".into(), "512".into(), "--security-opt".into(), "no-new-privileges".into()]);
    let dir = real(paths.dir);
    let mut mounted: Vec<PathBuf> = Vec::new();
    for folder in std::iter::once(dir.clone()).chain(paths.granted.iter().map(|g| real(g))) {
        if mounted.iter().any(|m| folder.starts_with(m)) {
            continue;
        }
        args.extend(["-v".into(), format!("{}:{}", folder.to_string_lossy(), container_path(&folder))]);
        mounted.push(folder);
    }
    let mut command = command.to_string();
    for script in &paths.scripts {
        let s = real(script);
        let inside = container_path(&s);
        args.extend(["-v".into(), format!("{}:{}:ro", s.to_string_lossy(), inside)]);
        command = command.replace(&*script.to_string_lossy(), &inside);
    }
    args.extend(["-w".into(), container_path(&dir)]);
    for name in policy.env.iter().filter(|n| allowed_env(n) && !matches!(n.as_str(), "PATH" | "HOME" | "SHELL" | "TMPDIR" | "USER")) {
        if let Ok(value) = std::env::var(name) {
            args.extend(["-e".into(), format!("{name}={value}")]);
        }
    }
    args.push(policy.image.clone());
    args.extend(["sh".into(), "-lc".into(), command]);
    Launch { program: "docker".into(), args, env: None, backend: "docker" }
}

/// Turn a run that the sandbox stopped into a plain explanation the agent can pass on.
pub fn explain(result: &mut Value, backend: &str) {
    let Some(obj) = result.as_object_mut() else { return };
    obj.insert("sandbox".into(), json!(backend));
    if backend == "none" {
        return;
    }
    let text = obj.get("stdout").and_then(Value::as_str).unwrap_or("").to_string();
    let blocked = text.contains("Operation not permitted")
        || text.contains("operation not permitted")
        || text.contains("sandbox-exec:")
        || text.contains("Read-only file system");
    if blocked && obj.get("ok").and_then(Value::as_bool) != Some(true) {
        obj.insert(
            "sandbox_note".into(),
            json!("The sandbox blocked part of this: commands can write only in granted folders, temp and package \
                   caches, and can't read keys, keychains or browser data. Tell the user; don't work around it."),
        );
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn missing_or_off_policy_runs_unsandboxed() {
        assert_eq!(Policy::from_args(&json!({})), Policy::off());
        assert_eq!(Policy::from_args(&json!({"sandbox": {"enabled": false}})).enabled, false);
        assert_eq!(Policy::from_args(&json!({"sandbox": {"backend": "none"}})).enabled, false);
    }

    #[test]
    fn secret_looking_variables_are_never_forwarded() {
        let p = Policy::from_args(&json!({"sandbox": {"env": ["PATH", "OPENAI_API_KEY", "GITHUB_TOKEN", "LANG", "DYLD_INSERT_LIBRARIES", "1BAD"]}}));
        assert_eq!(p.env, vec!["PATH".to_string(), "LANG".to_string()]);
    }

    #[test]
    fn bad_images_are_ignored() {
        let p = Policy::from_args(&json!({"sandbox": {"image": "--privileged"}}));
        assert_eq!(p.image, "python:3.12-slim");
        let p = Policy::from_args(&json!({"sandbox": {"image": "alpine:3.20"}}));
        assert_eq!(p.image, "alpine:3.20");
    }

    #[cfg(target_os = "macos")]
    mod mac {
        use super::super::*;
        use std::fs;

        fn run(policy: &Policy, command: &str, paths: &Paths) -> (bool, String) {
            let launch = launch(policy, command, paths).unwrap().unwrap();
            let mut cmd = std::process::Command::new(&launch.program);
            cmd.args(&launch.args).current_dir(paths.dir);
            if let Some(env) = &launch.env {
                cmd.env_clear().envs(env.iter().cloned());
            }
            let out = cmd.output().unwrap();
            let text = format!("{}{}", String::from_utf8_lossy(&out.stdout), String::from_utf8_lossy(&out.stderr));
            (out.status.success(), text)
        }

        fn setup(tag: &str) -> (PathBuf, PathBuf, PathBuf, PathBuf) {
            let root = std::env::temp_dir().join(format!("lumio-sbx-{tag}-{}", std::process::id()));
            let _ = fs::remove_dir_all(&root);
            let (work, home, data) = (root.join("work"), root.join("home"), root.join("data"));
            for d in [&work, &home.join(".ssh"), &data, &root.join("elsewhere")] {
                fs::create_dir_all(d).unwrap();
            }
            fs::write(home.join(".ssh/id_test"), "SECRET-KEY").unwrap();
            fs::write(data.join("token"), "LUMIO-TOKEN").unwrap();
            (root, work, home, data)
        }

        fn on() -> Policy {
            Policy::from_args(&json!({"sandbox": {"enabled": true, "backend": "os"}}))
        }

        #[test]
        fn writes_only_inside_the_working_folder() {
            let (root, work, home, data) = setup("write");
            let paths = Paths { dir: &work, granted: vec![work.clone()], scripts: vec![], data_dir: data, home: Some(home.clone()) };
            let (ok, text) = run(&on(), "echo hi > inside.txt", &paths);
            assert!(ok, "{text}");
            assert!(work.join("inside.txt").exists());
            // Temp is writable on purpose, so the "elsewhere" folder is a real one under the home folder.
            let elsewhere = dirs::home_dir().unwrap().join(format!(".lumio-sbx-test-{}", std::process::id()));
            fs::create_dir_all(&elsewhere).unwrap();
            let outside = elsewhere.join("outside.txt");
            let (ok, _) = run(&on(), &format!("echo hi > '{}'", outside.display()), &paths);
            let wrote = outside.exists();
            let _ = fs::remove_dir_all(&elsewhere);
            assert!(!ok);
            assert!(!wrote);
            // Granting the whole home folder still keeps keys out of reach.
            let home_wide = Paths { dir: &work, granted: vec![work.clone(), home.clone()], scripts: vec![], data_dir: root.join("data"), home: Some(home.clone()) };
            let (ok, _) = run(&on(), &format!("echo x >> '{}'", home.join(".ssh/id_test").display()), &home_wide);
            assert!(!ok);
            assert_eq!(fs::read_to_string(home.join(".ssh/id_test")).unwrap(), "SECRET-KEY");
            let _ = fs::remove_dir_all(&root);
        }

        #[test]
        fn secrets_and_lumio_data_cannot_be_read() {
            let (root, work, home, data) = setup("read");
            let script = data.join("run.py");
            fs::write(&script, "print(1)").unwrap();
            let paths = Paths { dir: &work, granted: vec![work.clone()], scripts: vec![script.clone()], data_dir: data.clone(), home: Some(home.clone()) };
            let (_, text) = run(&on(), &format!("cat '{}'", home.join(".ssh/id_test").display()), &paths);
            assert!(!text.contains("SECRET-KEY"), "{text}");
            let (_, text) = run(&on(), &format!("cat '{}'", data.join("token").display()), &paths);
            assert!(!text.contains("LUMIO-TOKEN"), "{text}");
            let (ok, text) = run(&on(), &format!("cat '{}'", script.display()), &paths);
            assert!(ok && text.contains("print(1)"), "{text}");
            let _ = fs::remove_dir_all(&root);
        }

        #[test]
        fn secret_environment_is_not_passed_on() {
            let (root, work, home, data) = setup("env");
            std::env::set_var("LUMIO_TEST_API_KEY", "leaked");
            let paths = Paths { dir: &work, granted: vec![work.clone()], scripts: vec![], data_dir: data, home: Some(home) };
            let (ok, text) = run(&on(), "echo \"[$LUMIO_TEST_API_KEY]\"", &paths);
            assert!(ok, "{text}");
            assert!(text.contains("[]"), "{text}");
            let _ = fs::remove_dir_all(&root);
        }

        #[test]
        fn network_can_be_switched_off() {
            let (root, work, home, data) = setup("net");
            let mut policy = on();
            policy.network = false;
            let paths = Paths { dir: &work, granted: vec![work.clone()], scripts: vec![], data_dir: data, home: Some(home) };
            let (ok, _) = run(&policy, "curl -sS --max-time 5 -o /dev/null https://example.com", &paths);
            assert!(!ok);
            let _ = fs::remove_dir_all(&root);
        }
    }
}
