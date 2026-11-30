import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const desktop = fileURLToPath(new URL("../", import.meta.url));
const core = path.resolve(desktop, "..");
const build = path.resolve(desktop, "build");
const output = path.join(build, "windows-python");
const version = "3.13.17";
const archiveName = `python-${version}-embed-amd64.zip`;
const archiveHash = "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38";

function run(command, args, cwd = desktop, stdout = "inherit") {
  const result = spawnSync(command, args, {
    cwd,
    env: { ...process.env, UV_CACHE_DIR: path.join(build, "uv-cache") },
    stdio: ["ignore", stdout, "inherit"],
    windowsHide: true,
  });
  if (result.error) throw result.error;
  if (result.status !== 0) throw new Error(`${command} failed with code ${result.status}`);
}

function removeBuildDirectory(directory) {
  if (!fs.existsSync(directory)) return;
  const resolved = fs.realpathSync(directory);
  if (resolved !== directory || path.dirname(resolved) !== fs.realpathSync(build)) {
    throw new Error(`Unexpected build directory: ${directory}`);
  }
  fs.rmSync(resolved, { recursive: true });
}

if (process.platform !== "win32" || process.arch !== "x64") {
  throw new Error("The Windows x64 Python bundle must be prepared on Windows x64.");
}

fs.mkdirSync(build, { recursive: true });
const work = fs.mkdtempSync(path.join(build, "python-stage-"));
try {
  const archive = path.join(work, archiveName);
  const response = await fetch(`https://www.python.org/ftp/python/${version}/${archiveName}`, {
    signal: AbortSignal.timeout(120000),
  });
  if (!response.ok) throw new Error(`Python download returned HTTP ${response.status}`);
  const bytes = Buffer.from(await response.arrayBuffer());
  if (createHash("sha256").update(bytes).digest("hex") !== archiveHash) {
    throw new Error(`Checksum mismatch for ${archiveName}`);
  }
  fs.writeFileSync(archive, bytes);

  const bundle = path.join(work, "python");
  const requirements = path.join(work, "requirements.txt");
  const packages = path.join(bundle, "Lib", "site-packages");
  fs.mkdirSync(packages, { recursive: true });
  run("tar.exe", ["-xf", archive, "-C", bundle]);
  fs.writeFileSync(path.join(bundle, "python313._pth"), [
    "python313.zip", ".", "Lib\\site-packages", "..", "..\\python_src", "",
  ].join("\r\n"));

  const python = path.join(bundle, "python.exe");
  run("uv", ["export", "--locked", "--all-packages", "--no-dev", "--no-emit-workspace", "--no-header",
    "--output-file", requirements], core, "ignore");
  run("uv", ["pip", "install", "--python", python, "--target", packages, "--only-binary", ":all:",
    "--require-hashes", "--no-deps", "--requirement", requirements]);
  run(python, ["-X", "utf8", "-B", "-c", "import fastapi, httpx, jmespath, openai, playwright.async_api, socksio, sqlite3, uvicorn, websockets"]);

  removeBuildDirectory(output);
  fs.renameSync(bundle, output);
  console.log(`Built Windows x64 Python ${version} runtime.`);
} finally {
  removeBuildDirectory(work);
}
