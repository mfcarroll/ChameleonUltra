# Thin codecs

Each `.c` file here is one LF card type: `encode`, `decode`, and a `protocol` entry with the card's air format in
`mod`. The shared modulators build the waveform. The Makefile compiles every `.c` file in this folder. Give a new file
a name that no other firmware source file has. `../lf_protocol_list.h` turns the type on.

If one wrong bit can turn a frame of an ASK or FSK type into another valid card, set `three_frames`. The shared readers
then wait for a third equal frame. The PSK reader always does. If a real card still needs more time than the readers
allow, set `timeout_frames`.
