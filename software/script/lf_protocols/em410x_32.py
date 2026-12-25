"""EM410x cards at RF/32"""

from chameleon_enum import TagSpecificType
from lf_protocols.em410x_16 import EM410xRate

PROTOCOL = EM410xRate(TagSpecificType.EM410X_32, 32)
