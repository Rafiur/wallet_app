"""Exceptions raised by the decoder."""


class DecodeError(Exception):
    """A PDF could not be decoded (e.g. a reference font lacks a usable GSUB)."""
