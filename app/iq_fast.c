// Signed interleaved IQ. Reset the chirp recurrence at each track knot and
// every 2048 samples to bound the accumulated phase error.
#include <stddef.h>
#include <stdint.h>
#include <math.h>

void mix_iq(const int8_t *src, float *dst, size_t count,
            double phase, double step, double acceleration) {
    const double tau = -6.283185307179586;
    const double ar = cos(tau*acceleration), ai = sin(tau*acceleration);
    for (size_t j=0; j<count; j+=2048) {
        double p = tau*(phase + j*(step + 0.5*j*acceleration));
        double w = tau*(step + (j+0.5)*acceleration);
        double r=cos(p), i=sin(p), wr=cos(w), wi=sin(w);
        for (size_t k=j; k<count && k<j+2048; ++k) {
            double x=src[2*k], y=src[2*k+1];
            dst[2*k] = x*r-y*i;
            dst[2*k+1] = x*i+y*r;
            double tmp = r*wr-i*wi;
            i = r*wi+i*wr;
            r = tmp;
            tmp = wr*ar-wi*ai;
            wi = wr*ai+wi*ar;
            wr = tmp;
        }
    }
}

// Symmetric FIR. Evaluate only the output instants retained by decimation.
void decimate_iq(const float *src, const float *taps, size_t length,
                 size_t stride, size_t count, float *out) {
    for (size_t j=0; j<count; ++j) {
        const float *x=src+2*j*stride;
        float a=0, b=0;
        for (size_t k=0; k<length; ++k) {
            a+=taps[k]*x[2*k];
            b+=taps[k]*x[2*k+1];
        }
        out[2*j]=a;
        out[2*j+1]=b;
    }
}
