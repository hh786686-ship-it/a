#pragma once
#include <vector>
#include <stdexcept>
#include <cstdint>
// X2 LISTEN/DECODE, argmax policy from pinned upstream interleaved.py.
// EOS is a decision, not an extra decoder input. WAIT is never fed as text.
struct X2Protocol {
    int bos=1,eos=2,wait=32,emit=33,max_decode=64;
    template<class Audio,class Token,class Output>
    void frame(const float* row,Audio audio,Token token,Output output) const {
        if(audio(row)!=emit)return;
        int id=token(emit);
        for(int n=0;n<max_decode && id!=eos;++n){
            if(id<0)throw std::runtime_error("invalid token");
            if(id!=wait&&id!=emit&&id!=bos)output(id);
            id=token(id);
        }
    }
};
