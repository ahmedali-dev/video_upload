// SHA-256 for the upload checksum, ported from the legacy hashLib.js:
// a small WASM hasher (base64-embedded, self-tested against the known
// "abc" digest …f20015ad — v35 fixed a wrong digest that made it always
// fall back) with a pure-JS implementation as fallback. Used by the hash
// worker, and on the main thread if the worker is unavailable.

const WASM_B64 = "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";

const K = new Uint32Array(64);
const H0 = new Uint32Array(8);
(() => {
  const primes: number[] = [];
  for (let n = 2; primes.length < 64; n++) if (primes.every((p) => n % p)) primes.push(n);
  const frac = (x: number) => Math.floor((x - Math.floor(x)) * 4294967296);
  primes.forEach((p, i) => {
    K[i] = frac(Math.cbrt(p));
    if (i < 8) H0[i] = frac(Math.sqrt(p));
  });
})();

export interface Hasher {
  update(data: Uint8Array): void;
  hex(): string;
}

export class Sha256 implements Hasher {
  private h = new Uint32Array(H0);
  private buf = new Uint8Array(64);
  private n = 0;
  private len = 0;
  private w = new Uint32Array(64);

  private block(d: Uint8Array, o: number): void {
    const w = this.w;
    const h = this.h;
    for (let i = 0; i < 16; i++) {
      const j = o + i * 4;
      w[i] = ((d[j] as number) << 24) | ((d[j + 1] as number) << 16) | ((d[j + 2] as number) << 8) | (d[j + 3] as number);
    }
    for (let i = 16; i < 64; i++) {
      const a = w[i - 15] as number;
      const b = w[i - 2] as number;
      w[i] = ((w[i - 16] as number) + (((a >>> 7) | (a << 25)) ^ ((a >>> 18) | (a << 14)) ^ (a >>> 3)) + (w[i - 7] as number) +
              (((b >>> 17) | (b << 15)) ^ ((b >>> 19) | (b << 13)) ^ (b >>> 10))) | 0;
    }
    let a = h[0] as number, b = h[1] as number, c = h[2] as number, d2 = h[3] as number;
    let e = h[4] as number, f = h[5] as number, g = h[6] as number, hh = h[7] as number;
    for (let i = 0; i < 64; i++) {
      const t1 = (hh + (((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7))) + ((e & f) ^ (~e & g)) + (K[i] as number) + (w[i] as number)) | 0;
      const t2 = ((((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10))) + ((a & b) ^ (a & c) ^ (b & c))) | 0;
      hh = g; g = f; f = e; e = (d2 + t1) | 0; d2 = c; c = b; b = a; a = (t1 + t2) | 0;
    }
    h[0] = (h[0] as number) + a; h[1] = (h[1] as number) + b; h[2] = (h[2] as number) + c; h[3] = (h[3] as number) + d2;
    h[4] = (h[4] as number) + e; h[5] = (h[5] as number) + f; h[6] = (h[6] as number) + g; h[7] = (h[7] as number) + hh;
  }

  update(data: Uint8Array): void {
    const len = data.length;
    this.len += len;
    let i = 0;
    if (this.n) {
      const take = Math.min(64 - this.n, len);
      this.buf.set(data.subarray(0, take), this.n);
      this.n += take;
      i = take;
      if (this.n === 64) { this.block(this.buf, 0); this.n = 0; }
    }
    for (; i + 64 <= len; i += 64) this.block(data, i);
    if (i < len) { this.buf.set(data.subarray(i), 0); this.n = len - i; }
  }

  hex(): string {
    const bits = this.len * 8;
    const pad = new Uint8Array((this.n < 56 ? 64 : 128) - this.n);
    pad[0] = 0x80;
    const dv = new DataView(pad.buffer);
    dv.setUint32(pad.length - 8, Math.floor(bits / 4294967296));
    dv.setUint32(pad.length - 4, bits >>> 0);
    this.update(pad);
    return Array.from(this.h, (x) => x.toString(16).padStart(8, "0")).join("");
  }
}

interface WasmExports {
  memory: WebAssembly.Memory;
  k_ptr(): number;
  h_ptr(): number;
  in_ptr(): number;
  in_size(): number;
  reset(): void;
  update(n: number): void;
  final(): number;
}

let wasm: WasmExports | null = null;

export class WasmSha implements Hasher {
  private cap: number;
  private inp: number;
  constructor() {
    const x = wasm as WasmExports;
    new Uint32Array(x.memory.buffer, x.h_ptr(), 8).set(H0);
    x.reset();
    this.cap = x.in_size();
    this.inp = x.in_ptr();
  }
  update(d: Uint8Array): void {
    const x = wasm as WasmExports;
    for (let i = 0; i < d.length;) {
      const n = Math.min(this.cap, d.length - i);
      new Uint8Array(x.memory.buffer).set(d.subarray(i, i + n), this.inp);
      x.update(n);
      i += n;
    }
  }
  hex(): string {
    const x = wasm as WasmExports;
    const p = x.final();
    return Array.from(new Uint8Array(x.memory.buffer, p, 32), (b) => b.toString(16).padStart(2, "0")).join("");
  }
}

export function initWasm(): boolean {
  try {
    if (typeof WebAssembly !== "object") return false;
    const bin = atob(WASM_B64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    const x = new WebAssembly.Instance(new WebAssembly.Module(bytes), {}).exports as unknown as WasmExports;
    new Uint32Array(x.memory.buffer, x.k_ptr(), 64).set(K);
    wasm = x;
    const h = new WasmSha();
    h.update(new Uint8Array([97, 98, 99])); // "abc"
    if (h.hex() !== "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad") wasm = null;
  } catch {
    wasm = null;
  }
  return !!wasm;
}

export function wasmReady(): boolean {
  return !!wasm;
}

export async function hashBlob(
  file: Blob,
  newHasher: () => Hasher,
  onProgress: (done: number) => void,
  isCancelled: () => boolean,
): Promise<string> {
  const h = newHasher();
  const CH = 8 * 1024 * 1024;
  let next: Promise<ArrayBuffer> | null = file.size ? file.slice(0, CH).arrayBuffer() : null;
  for (let p = 0; p < file.size; p += CH) {
    if (isCancelled()) throw new Error("cancelled");
    const buf = await next; // read the next slice while this one is hashed
    next = p + CH < file.size ? file.slice(p + CH, p + 2 * CH).arrayBuffer() : null;
    h.update(new Uint8Array(buf as ArrayBuffer));
    onProgress(Math.min(p + CH, file.size));
  }
  return h.hex();
}
