#pragma once
#include <stdint.h>
// As the Proxmark3's common/commonutil.h: each byte's bits reversed, the bytes in place
#define REV8(x) ((((x)>>7)&1)+((((x)>>6)&1)<<1)+((((x)>>5)&1)<<2)+((((x)>>4)&1)<<3)+((((x)>>3)&1)<<4)+((((x)>>2)&1)<<5)+((((x)>>1)&1)<<6)+(((x)&1)<<7))
#define REV16(x) (REV8(x) + (REV8 ((x) >> 8) << 8))
#define REV32(x) (REV16(x) + (REV16((x) >> 16) << 16))
#define REV64(x) (REV32(x) + ((uint64_t)(REV32((x) >> 32) << 32)))
uint32_t MemLeToUint4byte(const uint8_t *data);
