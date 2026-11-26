import fs from "node:fs";
import path from "node:path";

/** Installs the native launcher after applying GeeFox resources to the runtime it opens. */
export default async function afterPack(context) {
  if (context.electronPlatformName !== "win32") return;

  const { appOutDir, arch, outDir, packager } = context;
  const { projectDir } = packager;
  const hostSrc = path.resolve(projectDir, "build", "GeeFoxHost.exe");
  const iconPngSrc = path.resolve(projectDir, "build", "icon.png");
  const mainExe = path.join(appOutDir, "GeeFox Desktop.exe");
  const coreExe = path.join(appOutDir, "GeeFoxCore.exe");
  const resourcesDir = path.join(appOutDir, "resources");
  const resIconDest = path.join(resourcesDir, "icon.png");
  const pythonExe = path.join(resourcesDir, "python", "python.exe");

  if (!fs.existsSync(hostSrc)) {
    throw new Error(`[afterPack] Missing compiled build/GeeFoxHost.exe at ${hostSrc}`);
  }
  if (!fs.existsSync(mainExe)) {
    throw new Error(`[afterPack] Missing GeeFox Desktop.exe at ${mainExe}`);
  }
  if (!fs.existsSync(pythonExe)) {
    throw new Error("[afterPack] Missing the Windows Python runtime. Run pnpm run build:python.");
  }

  if (fs.existsSync(iconPngSrc) && !fs.existsSync(resIconDest)) {
    fs.copyFileSync(iconPngSrc, resIconDest);
  }

  // Edit and sign the runtime before its rename. The default Windows pass edits the launcher.
  await packager.signAndEditResources(
    mainExe, arch, outDir, path.basename(coreExe, ".exe"),
    packager.platformSpecificBuildOptions.requestedExecutionLevel,
  );
  fs.renameSync(mainExe, coreExe);
  fs.copyFileSync(hostSrc, mainExe);
}
