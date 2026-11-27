import fs from "node:fs";
import fsp from "node:fs/promises";
import path from "node:path";
import { setTimeout as delay } from "node:timers/promises";

const KEEP_LOCALES = new Set(["en-US.pak", "zh-CN.pak", "zh-TW.pak"]);

async function waitForWritable(filePath, timeoutMs = 45000) {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    let handle;
    try {
      handle = await fsp.open(filePath, "r+");
      await handle.close();
      return;
    } catch (error) {
      if (handle) await handle.close().catch(() => {});
      if (!["EBUSY", "EPERM", "EACCES"].includes(error.code) || Date.now() >= deadline) {
        throw error;
      }
      await delay(250);
    }
  }
}

/** Validates the bundled Windows Python runtime, prunes unused locales, and waits for AV locks to clear. */
export default async function afterPack(context) {
  const { appOutDir, electronPlatformName } = context;
  if (electronPlatformName === "win32") {
    const pythonExe = path.join(appOutDir, "resources", "python", "python.exe");
    if (!fs.existsSync(pythonExe)) {
      throw new Error("[afterPack] Missing the Windows Python runtime. Run pnpm run build:python.");
    }
  }

  const localesDir = path.join(appOutDir, "locales");
  if (fs.existsSync(localesDir)) {
    const entries = await fsp.readdir(localesDir, { withFileTypes: true });
    await Promise.all(
      entries
        .filter((entry) => entry.isFile() && entry.name.endsWith(".pak") && !KEEP_LOCALES.has(entry.name))
        .map((entry) => fsp.unlink(path.join(localesDir, entry.name))),
    );
  }

  if (electronPlatformName === "win32") {
    await waitForWritable(path.join(appOutDir, "GeeFox Desktop.exe"));
  }
}
