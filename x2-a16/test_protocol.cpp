#include "protocol.h"
#include <cassert>
#include <iostream>
int main(){
    X2Protocol p;std::vector<int> fed,out;float row=0;
    p.frame(&row,[](auto){return 32;},[&](int id){fed.push_back(id);return 2;},[&](int id){out.push_back(id);});
    assert(fed.empty()&&out.empty());
    p.frame(&row,[](auto){return 33;},[&](int id){fed.push_back(id);return id==33?100:id==100?101:2;},[&](int id){out.push_back(id);});
    assert((fed==std::vector<int>{33,100,101}));assert((out==std::vector<int>{100,101}));
    p.frame(&row,[](auto){return 33;},[](int){return 2;},[&](int id){out.push_back(id);});assert(out.size()==2);
    p.max_decode=2;fed.clear();out.clear();
    p.frame(&row,[](auto){return 33;},[&](int id){fed.push_back(id);return 42;},[&](int id){out.push_back(id);});
    assert((fed==std::vector<int>{33,42,42}));assert((out==std::vector<int>{42,42}));
    std::cout<<"X2 protocol tests passed\n";
}
