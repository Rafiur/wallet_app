"""Per-encoding decode helpers.

The Type0 font surgery lives in `type0.Type0Decoder` (used by
`bangla_decoder.permissive`). `decode_bijoy`/`decode_passthrough` are legacy
duck-typed helpers; the live decode path is `permissive.decode_permissive`.
"""
from .bijoy import decode_bijoy
from .passthrough import decode_passthrough

__all__ = ["decode_bijoy", "decode_passthrough"]
