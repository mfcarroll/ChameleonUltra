#include "line_fit.h"

#include <math.h>

#define PI_F (3.14159265358979f)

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
        for (int k = 0; k < h; k++) {
            const float a = -2.0f * PI_F * k / len;
            const float wr = cosf(a), wi = sinf(a);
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

// |X[k]| of the N-point real DFT, from Z, the N / 2-point complex DFT of the samples packed as (even, odd).
static float real_bin(float ar, float ai, float br, float bi, int k, int nfft) {
    const float er = 0.5f * (ar + br), ei = 0.5f * (ai - bi);
    const float or_ = 0.5f * (ai + bi), oi = -0.5f * (ar - br);
    const float a = 2.0f * PI_F * k / nfft, c = cosf(a), s = sinf(a);
    const float xr = er + c * or_ + s * oi, xi = ei + c * oi - s * or_;
    return sqrtf(xr * xr + xi * xi);
}

// Leaves |X[k]| at work[k], k < nfft / 2.
static void mags(const int16_t *x, uint32_t n, uint32_t nfft, float *work) {
    if (n > nfft) n = nfft;
    const float m = mean16(x, n);
    for (uint32_t i = 0; i < n; i++) {
        work[i] = (x[i] - m) * (0.5f - 0.5f * cosf(2.0f * PI_F * i / (n - 1)));
    }
    for (uint32_t i = n; i < nfft; i++) {
        work[i] = 0.0f;
    }
    const int half = (int)nfft / 2;
    fft_complex(work, half);
    for (int k = 1; k <= half / 2; k++) {
        const int j = half - k;
        const float ar = work[2 * k], ai = work[2 * k + 1], br = work[2 * j], bi = work[2 * j + 1];
        const float mk = real_bin(ar, ai, br, bi, k, (int)nfft), mj = real_bin(br, bi, ar, ai, j, (int)nfft);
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

static float median_f(float *v, int n) {
    for (int i = 1; i < n; i++) {
        const float t = v[i];
        int j = i - 1;
        while (j >= 0 && v[j] > t) {
            v[j + 1] = v[j];
            j--;
        }
        v[j + 1] = t;
    }
    return (n & 1) ? v[n / 2] : 0.5f * (v[n / 2 - 1] + v[n / 2]);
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
