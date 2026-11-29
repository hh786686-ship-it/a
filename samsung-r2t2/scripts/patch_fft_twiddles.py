#!/usr/bin/env python3
"""Cache identical DFT and FFT twiddle values, preserving float arithmetic."""
import pathlib,sys
p=pathlib.Path(sys.argv[1])/"crisp_audio/src/audio_tower.cpp"
s=p.read_text()
a=s.index("void crisp_audio_dft(")
b=s.index("void crisp_audio_fft_wrapper(",a)
part=s[a:b]
part=part.replace("    for (int k = 0; k < N; k++) {", """    static thread_local std::map<int,std::vector<float>> cache;
    auto& coeff=cache[N];
    if(coeff.empty()){
        coeff.resize(size_t(N)*N*2);
        for(int k=0;k<N;k++)for(int n=0;n<N;n++){
            float ang=-2.0f*(float)M_PI*(float)k*(float)n/(float)N;
            coeff[2*(size_t(k)*N+n)]=std::cos(ang);
            coeff[2*(size_t(k)*N+n)+1]=std::sin(ang);
        }
    }
    for (int k = 0; k < N; k++) {""",1)
old="""            float ang = -2.0f * (float)M_PI * (float)k * (float)n / (float)N;
            re += in[n] * std::cos(ang);
            im += in[n] * std::sin(ang);"""
assert part.count(old)==1
part=part.replace(old,"""            re += in[n] * coeff[2*(size_t(k)*N+n)];
            im += in[n] * coeff[2*(size_t(k)*N+n)+1];""")
old="""    for (int k = 0; k < half_N; k++) {
        float ang = -2.0f * (float)M_PI * (float)k / (float)N;
        float re = std::cos(ang);
        float im = std::sin(ang);"""
assert part.count(old)==1
part=part.replace(old,"""    static thread_local std::map<int,std::vector<float>> cache;
    auto& coeff=cache[N];
    if(coeff.empty()){
        coeff.resize(N);
        for(int k=0;k<half_N;k++){
            float ang=-2.0f*(float)M_PI*(float)k/(float)N;
            coeff[2*k]=std::cos(ang);coeff[2*k+1]=std::sin(ang);
        }
    }
    for (int k = 0; k < half_N; k++) {
        float re=coeff[2*k],im=coeff[2*k+1];""")
p.write_text("#include <map>\n"+s[:a]+part+s[b:])
