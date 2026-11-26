import fs from "node:fs/promises";
import path from "node:path";
import { setTimeout } from "node:timers/promises";

async function move(source, destination) {
  for (let attempt = 0; ; attempt += 1) {
    try {
      await fs.rename(source, destination);
      return;
    } catch (error) {
      if (attempt === 9 || !["EPERM", "EBUSY", "EACCES"].includes(error.code)) throw error;
      await setTimeout(250 * (attempt + 1));
    }
  }
}

async function linkRuntimeAsset(source, destination) {
  try {
    await fs.link(source, destination);
  } catch (error) {
    if (!["EXDEV", "EPERM", "EACCES", "ENOSYS", "ENOTSUP", "EOPNOTSUPP"].includes(error.code)) throw error;
    await fs.copyFile(source, destination);
  }
}

export default async function afterSign({ appOutDir, electronPlatformName }) {
  if (electronPlatformName !== "win32") return;

  const runtimeDir = path.join(appOutDir, "resources");
  const appResources = path.join(runtimeDir, "resources");
  const runtimeExecutable = "GeeFoxCore.exe";
  const [entries, resources, resolvedOutput] = await Promise.all([
    fs.readdir(appOutDir, { withFileTypes: true }),
    fs.readdir(runtimeDir, { withFileTypes: true }),
    fs.realpath(appOutDir),
  ]);
  if ([...entries, ...resources].some((entry) => entry.isSymbolicLink())
    || resources.some((entry) => entry.name === "resources")
    || entries.some((entry) => /\.exe$/i.test(entry.name) && !["GeeFox Desktop.exe", runtimeExecutable].includes(entry.name))
    || resolvedOutput.toLowerCase() !== path.resolve(appOutDir).toLowerCase()) {
    throw new Error("[afterSign] Unexpected Windows output directory layout.");
  }

  // The original resources directory remains the source of the icon, backend, and app files.
  // Electron also resolves app.asar and Chromium assets from the relocated executable.
  await fs.mkdir(appResources);
  await linkRuntimeAsset(path.join(runtimeDir, "app.asar"), path.join(appResources, "app.asar"));
  if (resources.some((entry) => entry.name === "app.asar.unpacked" && entry.isDirectory())) {
    await fs.cp(path.join(runtimeDir, "app.asar.unpacked"), path.join(appResources, "app.asar.unpacked"), { recursive: true });
  }
  const browserAssetExtensions = new Set([".dll", ".pak", ".bin", ".dat", ".json"]);
  for (const entry of entries) {
    const source = path.join(appOutDir, entry.name);
    const destination = path.join(runtimeDir, entry.name);
    if (entry.name === runtimeExecutable) {
      await move(source, destination);
    } else if (entry.name === "locales") {
      await fs.mkdir(destination);
      for (const locale of await fs.readdir(source)) {
        await linkRuntimeAsset(path.join(source, locale), path.join(destination, locale));
      }
    } else if (entry.isFile() && browserAssetExtensions.has(path.extname(entry.name))) {
      await linkRuntimeAsset(source, destination);
    }
  }
  // The pre-extracted Electron distribution includes this build-time version marker.
  if (entries.some((entry) => entry.name === "version" && entry.isFile())) {
    await fs.unlink(path.join(appOutDir, "version"));
  }
  console.log("[afterSign] Installed GeeFox Desktop.exe -> resources/GeeFoxCore.exe");
}
