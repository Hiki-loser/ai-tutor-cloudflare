import { copyFile, mkdir, readdir, rm } from "node:fs/promises";
import { join } from "node:path";

const target = ".worker-build";
await rm(target, { recursive: true, force: true });

for (const dir of ["", "llm", "prompts", "features", "eval"]) {
  const path = join("ai_tutor", dir);
  await mkdir(join(target, path), { recursive: true });
  for (const file of await readdir(path, { withFileTypes: true })) {
    if (file.isFile() && file.name.endsWith(".py")) {
      await copyFile(join(path, file.name), join(target, path, file.name));
    }
  }
}

for (const name of ["worker.py", "cloud_auth.py", "cloud_workspace.py"]) {
  await copyFile(join("cloudflare", name), join(target, name));
}
