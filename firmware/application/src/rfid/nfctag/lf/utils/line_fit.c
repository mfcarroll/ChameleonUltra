#include "line_fit.h"

#include <math.h>

#define PI_F (3.14159265358979f)
// The window and the FFT's twiddles turn by a fixed angle each step: rotated, and set exactly every RESYNC steps so
// float error can't build up. cosf() and sinf() on every sample and bin took most of a fit's time on the device.
#define RESYNC 32

static float mean16(const int16_t *x, uint32_t n) {
    float m = 0.0f;
    for (uint32_t i = 0; i < n; i++) {
        m += x[i];
    }
    return n ? m / (float)n : 0.0f;
}

// In place, radix 2: the DFT of m complex values (interleaved re, im); m a power of 2.
static void fft_complex(float *z, int m) {
    for (int i = 1, j = 0; i < m; i++) {
        int bit = m >> 1;
        for (; j & bit; bit >>= 1) {
            j ^= bit;
        }
        j ^= bit;
        if (i < j) {
            const float tr = z[2 * i], ti = z[2 * i + 1];
            z[2 * i] = z[2 * j];
            z[2 * i + 1] = z[2 * j + 1];
            z[2 * j] = tr;
            z[2 * j + 1] = ti;
        }
    }
    for (int len = 2; len <= m; len <<= 1) {
        const int h = len >> 1;
        const float step = -2.0f * PI_F / len, sr = cosf(step), si = sinf(step);
        float wr = 1.0f, wi = 0.0f;
        for (int k = 0; k < h; k++) {
            if (k % RESYNC == 0) {
                wr = cosf(step * k);
                wi = sinf(step * k);
            } else {
                const float t = wr * sr - wi * si;
                wi = wr * si + wi * sr;
                wr = t;
            }
            for (int i = k; i < m; i += len) {
                float *p = z + 2 * i, *q = z + 2 * (i + h);
                const float tr = q[0] * wr - q[1] * wi, ti = q[0] * wi + q[1] * wr;
                q[0] = p[0] - tr;
                q[1] = p[1] - ti;
                p[0] += tr;
                p[1] += ti;
            }
        }
    }
}

// |X[k]| of the N-point real DFT, from Z, the N / 2-point complex DFT of the samples packed as (even, odd); (c, s) is
// the angle 2 pi k / N.
static float real_bin(float ar, float ai, float br, float bi, float c, float s) {
    const float er = 0.5f * (ar + br), ei = 0.5f * (ai - bi);
    const float or_ = 0.5f * (ai + bi), oi = -0.5f * (ar - br);
    const float xr = er + c * or_ + s * oi, xi = ei + c * oi - s * or_;
    return sqrtf(xr * xr + xi * xi);
}

// Leaves |X[k]| at work[k], k < nfft / 2.
static void mags(const int16_t *x, uint32_t n, uint32_t nfft, float *work) {
    if (n > nfft) n = nfft;
    const float m = mean16(x, n);
    const float wstep = 2.0f * PI_F / (float)(n - 1), wcr = cosf(wstep), wsr = sinf(wstep);
    float wc = 1.0f, ws = 0.0f;
    for (uint32_t i = 0; i < n; i++) {
        if (i % RESYNC == 0) {
            wc = cosf(wstep * i);
            ws = sinf(wstep * i);
        } else {
            const float t = wc * wcr - ws * wsr;
            ws = wc * wsr + ws * wcr;
            wc = t;
        }
        work[i] = (x[i] - m) * (0.5f - 0.5f * wc);
    }
    for (uint32_t i = n; i < nfft; i++) {
        work[i] = 0.0f;
    }
    const int half = (int)nfft / 2;
    fft_complex(work, half);
    const float bstep = 2.0f * PI_F / (float)nfft, bcr = cosf(bstep), bsr = sinf(bstep);
    float c = 1.0f, s = 0.0f;
    for (int k = 1; k <= half / 2; k++) {
        if (k % RESYNC == 1) {
            c = cosf(bstep * k);
            s = sinf(bstep * k);
        } else {
            const float t = c * bcr - s * bsr;
            s = c * bsr + s * bcr;
            c = t;
        }
        const int j = half - k;  // its angle is pi minus k's
        const float ar = work[2 * k], ai = work[2 * k + 1], br = work[2 * j], bi = work[2 * j + 1];
        const float mk = real_bin(ar, ai, br, bi, c, s), mj = real_bin(br, bi, ar, ai, -c, s);
        work[2 * k] = mk;
        work[2 * j] = mj;
    }
    for (int k = 1; k < half; k++) {
        work[k] = work[2 * k];
    }
    work[0] = 0.0f;
}

static float goertzel(const int16_t *x, uint32_t n, float f, float fs) {
    const float m = mean16(x, n);
    const float w = 2.0f * PI_F * f / fs, c = 2.0f * cosf(w);
    // The Hann window's cosine by rotation: (hc, hs) turns by the window's step each sample.
    const float step = 2.0f * PI_F / (float)(n - 1), rc = cosf(step), rs = sinf(step);
    float hc = 1.0f, hs = 0.0f;
    float s1 = 0.0f, s2 = 0.0f;
    for (uint32_t i = 0; i < n; i++) {
        const float y = (x[i] - m) * (0.5f - 0.5f * hc);
        const float t = hc * rc - hs * rs;
        hs = hs * rc + hc * rs;
        hc = t;
        const float s0 = y + c * s1 - s2;
        s2 = s1;
        s1 = s0;
    }
    const float re = s1 - s2 * cosf(w), im = s2 * sinf(w);
    return sqrtf(re * re + im * im);
}

// The k-th smallest of v[0..n) (0-based), reordering v: Hoare's selection, linear on average. An insertion sort of
// the ~2000 bins took ~80 ms on the device.
static float select_k(float *v, int n, int k) {
    int lo = 0, hi = n - 1;
    while (lo < hi) {
        const float pivot = v[lo + (hi - lo) / 2];
        int i = lo, j = hi;
        while (i <= j) {
            while (v[i] < pivot) i++;
            while (v[j] > pivot) j--;
            if (i <= j) {
                const float t = v[i];
                v[i] = v[j];
                v[j] = t;
                i++;
                j--;
            }
        }
        if (k <= j) {
            hi = j;
        } else if (k >= i) {
            lo = i;
        } else {
            break;
        }
    }
    return v[k];
}

static float median_f(float *v, int n) {
    const float upper = select_k(v, n, n / 2);
    if (n & 1) {
        return upper;
    }
    // v[0..n/2) now holds the n/2 smallest: the lower middle value is their largest
    float lower = v[0];
    for (int i = 1; i < n / 2; i++) {
        if (v[i] > lower) lower = v[i];
    }
    return 0.5f * (lower + upper);
}

float line_fit(const int16_t *x, uint32_t n, uint32_t nfft, float fs, float min_hz, float *work, float *snr_db) {
    *snr_db = 0.0f;
    if (n < 64 || nfft > LINE_FIT_FFT_MAX) {
        return 0.0f;
    }
    const uint32_t used = n < nfft ? n : nfft;
    mags(x, used, nfft, work);
    const int half = (int)nfft / 2;
    const float binw = fs / nfft;
    int best = -1;
    for (int k = 2; k < half - 1; k++) {
        const float f = k * binw;
        if (f < min_hz) continue;
        if (work[k] >= work[k - 1] && work[k] >= work[k + 1] && (best < 0 || work[k] > work[best])) {
            best = k;
        }
    }
    if (best < 0) {
        return 0.0f;
    }
    // Refine with the Goertzel on the samples: 17 points across +-1 bin, then a parabola through the best three.
    const float f0 = best * binw, step = binw / 8.0f;
    float m[17];
    int bi = 0;
    for (int i = 0; i < 17; i++) {
        m[i] = goertzel(x, used, f0 + (i - 8) * step, fs);
        if (m[i] > m[bi]) bi = i;
    }
    float fp = f0 + (bi - 8) * step;
    float pk = m[bi];
    if (bi > 0 && bi < 16) {
        const float a = m[bi - 1], b = m[bi], c = m[bi + 1], den = a - 2.0f * b + c;
        if (den < 0.0f) {
            fp += 0.5f * (a - c) / den * step;
            pk = goertzel(x, used, fp, fs);
        }
    }
    // The noise is the median bin of the band the search covered.
    int cnt = 0;
    for (int k = 2; k < half - 1; k++) {
        if (k * binw >= min_hz) work[cnt++] = work[k];
    }
    // The zero-padded FFT samples the same windowed spectrum as the Goertzel over the used samples, so the scales match.
    const float noise = cnt ? median_f(work, cnt) : 0.0f;
    if (noise <= 0.0f) {
        return 0.0f;  // a constant input: no line, whatever the peak search found
    }
    *snr_db = 20.0f * log10f(pk / noise);
    return fp;
}

float line_phase(const int16_t *x, uint32_t n, float f, float fs) {
    if (n < 2) {
        return 0.0f;
    }
    const float m = mean16(x, n);
    const float w = 2.0f * PI_F * f / fs, c = (float)((n - 1) / 2);
    const float hstep = 2.0f * PI_F / (float)(n - 1);
    float re = 0.0f, im = 0.0f;
    for (uint32_t i = 0; i < n; i += RESYNC) {
        // Exact angles every RESYNC samples, rotated in between
        const float a0 = w * ((float)i - c), h0 = hstep * (float)i;
        float cr = cosf(a0), ci = sinf(a0), hc = cosf(h0), hs = sinf(h0);
        const float rr = cosf(w), ri = sinf(w), hr = cosf(hstep), hi = sinf(hstep);
        const uint32_t e = i + RESYNC < n ? i + RESYNC : n;
        for (uint32_t k = i; k < e; k++) {
            const float y = (x[k] - m) * (0.5f - 0.5f * hc);
            re += y * cr;
            im -= y * ci;
            const float t = cr * rr - ci * ri;
            ci = ci * rr + cr * ri;
            cr = t;
            const float u = hc * hr - hs * hi;
            hs = hs * hr + hc * hi;
            hc = u;
        }
    }
    return atan2f(im, re);
}
