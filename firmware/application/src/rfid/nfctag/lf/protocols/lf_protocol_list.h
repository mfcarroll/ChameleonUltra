// The LF types that run as thin codecs, in number order. Each LF_PROTOCOL(name) line names a `const protocol name`.
// A file that includes this list defines LF_PROTOCOL(name) first and undefines it afterwards, so this file has no
// include guard. To add a type, uncomment its line here and its number in tag_base_type.h. Keep the comment line
// between two types: it lets branches that each enable one type merge without a conflict.

// 100, EM410x at RF/64
LF_PROTOCOL(em410x)
// 101, EM410x at RF/16
LF_PROTOCOL(em410x_16)
// 102, EM410x at RF/32
LF_PROTOCOL(em410x_32)
// 104, EM410x Electra
LF_PROTOCOL(em410x_electra)
// 105, FDX-B
LF_PROTOCOL(fdxb)
// 110, Securakey
LF_PROTOCOL(securakey)
// 120, Gallagher
LF_PROTOCOL(gallagher)
// 130, G-Prox II, also sold as Guardall
LF_PROTOCOL(gproxii)
// 140, InstaFob
LF_PROTOCOL(instafob)
// 150, PAC/Stanley
LF_PROTOCOL(pac)
// 160, Presco
// LF_PROTOCOL(presco)
// 165, Visa2000
LF_PROTOCOL(visa2000)
// 170, Viking
LF_PROTOCOL(viking)
// 175, Noralsy
LF_PROTOCOL(noralsy)
// 180, Jablotron
LF_PROTOCOL(jablotron)
// 185, Nedap
LF_PROTOCOL(nedap)
// 190, the general raw type
LF_PROTOCOL(lf_raw)
// 200, HID Prox
LF_PROTOCOL(hidprox)
// 201, ioProx
LF_PROTOCOL(ioprox)
// 202, Farpointe / Pyramid
LF_PROTOCOL(pyramid)
// 203, Paradox
LF_PROTOCOL(paradox)
// 205, AWID
LF_PROTOCOL(awid)
// 207, WatchNET
LF_PROTOCOL(watchnet)
// 208, ICT
LF_PROTOCOL(ict)
// 209, Keri NXT
LF_PROTOCOL(keri_nxt)
// 210, FDX-A
LF_PROTOCOL(fdxa)
// 300, Indala 64-bit
LF_PROTOCOL(indala)
// 301, Indala 224-bit
LF_PROTOCOL(indala_224)
// 302, Keri
LF_PROTOCOL(keri)
// 303, NexWatch
LF_PROTOCOL(nexwatch)
// 310, IDTECK
LF_PROTOCOL(idteck)
// 320, Motorola Flexpass
// LF_PROTOCOL(flexpass)
// 321, Trovan
LF_PROTOCOL(trovan)
