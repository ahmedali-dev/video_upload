/* Freestanding SHA-256 for the upload page (no libc). The round constants and initial
   state are written in by the caller, so nothing is typed from memory here. */
typedef unsigned int u32; typedef unsigned long long u64; typedef unsigned char u8;
#define ROR(x, n) (((x) >> (n)) | ((x) << (32 - (n))))

static u32 K[64], H[8];
static u8 buf[64], out[32];
static u32 nbuf;
static u64 total;
static u8 inbuf[4u << 20];

static void block(const u8 *p) {
  u32 w[64];
  for (int i = 0; i < 16; i++)
    w[i] = (u32)p[4*i] << 24 | (u32)p[4*i+1] << 16 | (u32)p[4*i+2] << 8 | (u32)p[4*i+3];
  for (int i = 16; i < 64; i++) {
    u32 a = w[i-15], b = w[i-2];
    w[i] = w[i-16] + (ROR(a, 7) ^ ROR(a, 18) ^ (a >> 3)) + w[i-7] + (ROR(b, 17) ^ ROR(b, 19) ^ (b >> 10));
  }
  u32 a = H[0], b = H[1], c = H[2], d = H[3], e = H[4], f = H[5], g = H[6], h = H[7];
#define RND(a, b, c, d, e, f, g, h, i) { \
    u32 t1 = h + (ROR(e, 6) ^ ROR(e, 11) ^ ROR(e, 25)) + ((e & f) ^ (~e & g)) + K[i] + w[i]; \
    u32 t2 = (ROR(a, 2) ^ ROR(a, 13) ^ ROR(a, 22)) + ((a & b) ^ (a & c) ^ (b & c)); \
    d += t1; h = t1 + t2; }
  for (int i = 0; i < 64; i += 8) {
    RND(a, b, c, d, e, f, g, h, i);     RND(h, a, b, c, d, e, f, g, i + 1);
    RND(g, h, a, b, c, d, e, f, i + 2); RND(f, g, h, a, b, c, d, e, i + 3);
    RND(e, f, g, h, a, b, c, d, i + 4); RND(d, e, f, g, h, a, b, c, i + 5);
    RND(c, d, e, f, g, h, a, b, i + 6); RND(b, c, d, e, f, g, h, a, i + 7);
  }
  H[0] += a; H[1] += b; H[2] += c; H[3] += d; H[4] += e; H[5] += f; H[6] += g; H[7] += h;
}

u32 *k_ptr(void) { return K; }
u32 *h_ptr(void) { return H; }
u8 *in_ptr(void) { return inbuf; }
u32 in_size(void) { return sizeof inbuf; }
void reset(void) { nbuf = 0; total = 0; }

void update(u32 n) {
  const u8 *p = inbuf;
  total += n;
  if (nbuf) {
    while (n && nbuf < 64) { buf[nbuf++] = *p++; n--; }
    if (nbuf == 64) { block(buf); nbuf = 0; }
  }
  while (n >= 64) { block(p); p += 64; n -= 64; }
  while (n) { buf[nbuf++] = *p++; n--; }
}

u8 *final(void) {
  u64 bits = total * 8;
  buf[nbuf++] = 0x80;
  if (nbuf > 56) { while (nbuf < 64) buf[nbuf++] = 0; block(buf); nbuf = 0; }
  while (nbuf < 56) buf[nbuf++] = 0;
  for (int i = 0; i < 8; i++) buf[56 + i] = (u8)(bits >> (56 - 8 * i));
  block(buf);
  for (int i = 0; i < 8; i++) { out[4*i] = H[i] >> 24; out[4*i+1] = H[i] >> 16; out[4*i+2] = H[i] >> 8; out[4*i+3] = H[i]; }
  return out;
}
