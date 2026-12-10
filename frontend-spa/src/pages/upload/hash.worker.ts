// Hash worker: bundled by Vite as a hashed asset under /app/assets/
// (worker-src 'self'), replacing the legacy blob worker. One file at a
// time — the WASM module has a single state. Posts {type:"ready", wasm}
// once so the page (and the seed check) can tell which hashing path ran.
import { Sha256, WasmSha, hashBlob, initWasm, wasmReady } from "./hash";

interface HashMessage {
  type: "hash" | "cancel";
  id: number;
  file?: File;
}

initWasm();
const cancelled = new Set<number>();
let chain: Promise<void> = Promise.resolve();

self.onmessage = (e: MessageEvent<HashMessage>) => {
  const m = e.data;
  if (m.type === "cancel") {
    cancelled.add(m.id);
    return;
  }
  chain = chain.then(async () => {
    try {
      const hex = await hashBlob(
        m.file as File,
        () => (wasmReady() ? new WasmSha() : new Sha256()),
        (done) => self.postMessage({ type: "progress", id: m.id, done }),
        () => cancelled.has(m.id),
      );
      self.postMessage({ type: "done", id: m.id, hex });
    } catch {
      self.postMessage({ type: "fail", id: m.id });
    }
  });
};

self.postMessage({ type: "ready", wasm: wasmReady() });
