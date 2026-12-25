#include "protocols.h"

#define LF_PROTOCOL(name) extern const protocol name;
#include "lf_protocol_list.h"
#undef LF_PROTOCOL

static const protocol *const lf_protocols[] = {
#define LF_PROTOCOL(name) &name,
#include "lf_protocol_list.h"
#undef LF_PROTOCOL
    NULL,
};

const protocol *lf_protocol_at(uint8_t index) {
    return index < sizeof(lf_protocols) / sizeof(lf_protocols[0]) ? lf_protocols[index] : NULL;
}

const protocol *lf_protocol_find(tag_specific_type_t type) {
    for (const protocol *const *p = lf_protocols; *p != NULL; p++) {
        if ((*p)->tag_type == type) {
            return *p;
        }
    }
    return NULL;
}
