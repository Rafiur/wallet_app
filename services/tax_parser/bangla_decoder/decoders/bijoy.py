"""Path B: legacy ANSI "Bijoy" fonts (SutonnyMJ, ...).

These have no /ToUnicode; text extracts as ASCII that only looks like Bangla
through the font. We convert per text-span: Bijoy-font spans are converted to
Unicode, while Latin/English (and any already-Unicode) spans are kept verbatim
and the layout is preserved.

The conversion tables and the `Unicode` converter below are vendored inline
from bijoy2unicode (MPL-2.0, https://github.com/Mad-FOX/bijoy2unicode) so this
package needs no external runtime dependency for the Bijoy path. Per the
MPL-2.0 the source stays available and this notice is retained; only the code
derived from it (the vendored section) is covered by the MPL-2.0 -- the rest of
this project is unaffected.

Local fixes applied on top of the upstream source:
  * util.mbCharAt is bounds- and negative-index-safe. Upstream does a bare
    s[i], which raises IndexError on a span ending in a pre-kar and -- because
    Python wraps negative indices -- silently reads the last char when the
    reorder logic probes index -1 at the start of a string. Returning "" for
    any out-of-range index fixes both. (Upstream master patches only the
    IndexError, via a bare `except: pass` that returns None and then breaks
    string concatenation downstream.)
  * This font emits U+00FF for one conjunct glyph, whereas canonical Bijoy uses
    U+00B6 (which the table maps); we normalize U+00FF -> U+00B6 before
    conversion.
  * Unicode line/paragraph separators (U+2028/U+2029) are folded to LF.
  * doCharMap is sped up (byte-for-byte identical output): literal keys use
    str.replace and genuine-regex keys are compiled once, instead of re.sub per
    key on every call. ~2x faster end-to-end (~5.6x on the conversionMap pass).

Everything else -- the conversion maps and the reorder algorithm -- is kept
verbatim from the source, including the reverse convertUnicodeToBijoy direction
(UNUSED here). Note its upstream bug: it infinite-loops on a string starting
with a lone pre-kar, because the reorder index fails to advance. The forward
path always advances and is unaffected.
"""
import logging
import re
import types
import unicodedata

from ..fonts import font_kind
from ..reorder import reorder as _reorder

log = logging.getLogger(__name__)

# Font-private decorations the visual->logical reorder may leave behind, dropped
# from Unicode-Bangla spans in the mixed-encoding path (matches type0._PUA).
_PUA_LO, _PUA_HI = 0xE000, 0xF900


def _strip_pua(s):
    return "".join(c for c in s if not (_PUA_LO <= ord(c) < _PUA_HI))


# --------------------------------------------------------------------------- #
# Vendored bijoy2unicode helpers (MPL-2.0). Equivalent to the upstream `util`
# module, exposed as a `util` namespace so the converter body below is used
# verbatim. The one functional change is mbCharAt (see module docstring).
# --------------------------------------------------------------------------- #
def _mb_strlen(s):
    return len(s)


def _mb_char_at(s, i):
    # FIX: bounds- and negative-index-safe (upstream did a bare `s[i]`).
    return s[i] if 0 <= i < len(s) else ""


def _sub_string(string, frm, to):
    return string[frm:to]


def _preg_replace(src_key, key_val, text):
    return re.sub(src_key, key_val, text)


# Behavior-identical speedup for doCharMap. The upstream version ran
# re.sub(key, val) for every key on every call. Most keys are plain literals;
# for a literal key (no regex metacharacters) with a backreference-free value,
# str.replace is identical to re.sub but much faster, and the genuine-regex keys
# are compiled once instead of per call. The literal/regex split is decided
# SOLELY by `re.escape(key) == key` (plus a backslash guard on the value) -- so
# a key like ' +' (a quantifier that collapses space runs) or '\\|' stays on the
# regex path. Output is byte-for-byte unchanged; only speed differs.
_CHAR_MAP_STEPS = {}


def _compile_char_map(char_map):
    steps = []
    for key, val in char_map.items():
        if re.escape(key) == key and "\\" not in val:
            steps.append((True, key, val))               # literal -> str.replace
        else:
            steps.append((False, re.compile(key), val))  # regex  -> compiled.sub
    return steps


def _do_char_map(text, char_map):
    # Only the module-level maps are cached (their id is stable for the process
    # lifetime); any other map (e.g. the reverse direction's local table) is
    # compiled fresh per call, avoiding an id()-reuse cache hazard.
    steps = (_CHAR_MAP_STEPS[id(char_map)] if id(char_map) in _CHAR_MAP_STEPS
             else _compile_char_map(char_map))
    for is_literal, matcher, val in steps:
        text = text.replace(matcher, val) if is_literal else matcher.sub(val, text)
    return text


util = types.SimpleNamespace(
    mb_strlen=_mb_strlen,
    mbCharAt=_mb_char_at,
    subString=_sub_string,
    preg_replace=_preg_replace,
    doCharMap=_do_char_map,
)


# --------------------------------------------------------------------------- #
# Vendored from bijoy2unicode/converter.py (MPL-2.0), verbatim except for the
# removed `from . import util` import (the namespace above replaces it).
# --------------------------------------------------------------------------- #
preConversionMap = {
        ' +':' ',
        'yy':'y', # Double Hrosh-u-Kar
        'vv':'v', # Double Aa-Kar
        '­­':'­', # Double Jukto-L - L+Double-L = Triple L
        'y&':'y', # Hoshonto+Hrosh-u
        '„&':'„', # Hoshonto+Ri-Kar
        '‡u':'u‡', # ChondroBindu Error /Typing Mistake
        'wu':'uw', # ChondroBindu Error /Typing Mistake
        ' ,':',',
        ' \\|':'\\|',
        '\\\\ ':'',
        ' \\\\':'',
        '\\\\':'',
        '\n +':'\n',
        ' +\n':'\n',
        '\n\n\n\n\n':'\n\n',
        '\n\n\n\n':'\n\n',
        '\n\n\n':'\n\n'
}

conversionMap = {
    #  Vowels Start
    'Av': 'আ',
    'A': 'অ',
    'B': 'ই',
    'C': 'ঈ',
    'D': 'উ',
    'E': 'ঊ',
    'F': 'ঋ',
    'G': 'এ',
    'H': 'ঐ',
    'I': 'ও',
    'J': 'ঔ',
    #  Constants
    'K': 'ক',
    'L': 'খ',
    'M': 'গ',
    'N': 'ঘ',
    'O': 'ঙ',
    'P': 'চ',
    'Q': 'ছ',
    'R': 'জ',
    'S': 'ঝ',
    'T': 'ঞ',
    'U': 'ট',
    'V': 'ঠ',
    'W': 'ড',
    'X': 'ঢ',
    'Y': 'ণ',
    'Z': 'ত',
    '_': 'থ',
    '`': 'দ',
    'a': 'ধ',
    'b': 'ন',
    'c': 'প',
    'd': 'ফ',
    'e': 'ব',
    'f': 'ভ',
    'g': 'ম',
    'h': 'য',
    'i': 'র',
    'j': 'ল',
    'k': 'শ',
    'l': 'ষ',
    'm': 'স',
    'n': 'হ',
    'o': 'ড়',
    'p': 'ঢ়',
    'q': 'য়',
    'r': 'ৎ',
    's': 'ং',
    't': 'ঃ',
    'u': 'ঁ',
    #  Numbers
    '0': '০',
    '1': '১',
    '2': '২',
    '3': '৩',
    '4': '৪',
    '5': '৫',
    '6': '৬',
    '7': '৭',
    '8': '৮',
    '9': '৯',
    #  Kars
    '•': 'ঙ্',
    'v': 'া', #  Aa-Kar
    'w': 'ি', #  i-Kar
    'x': 'ী', #  I-Kar
    'y': 'ু', #  u-Kar
    'z': 'ু', #  u-Kar
    '“': 'ু', #  u-kar
    '–': 'ু', #  u-kar
    '~': 'ূ', #  U-kar
    'ƒ': 'ূ', #  U-kaar
    '‚': 'ূ', #  U-kaar
    '„„': 'ৃ', # Double Rri-kar Bug
    '„': 'ৃ', #  Ri-Kar
    '…': 'ৃ', #  Ri-Kar
    '†': 'ে', #  E-Kar
    '‡': 'ে', #  E-Kar
    'ˆ': 'ৈ', #  Oi-Kar
    '‰': 'ৈ', #  Oi-Kar
    'Š': 'ৗ', #  Ou-Kar
    '\\|': '।', #  Full-Stop
    '\\&': '্‌', #  Ho-shonto
    # 	Jukto Okkhor
    '\\^': '্ব',
    '‘': '্তু',
    '’': '্থ',
    '‹': '্ক',
    'Œ': '্ক্র',
    '”': 'চ্',
    '—': '্ত',
    '˜': 'দ্',
    '™': 'দ্',
    'š': 'ন্',
    '›': 'ন্',
    'œ': '্ন',
    'Ÿ': '্ব',
    '¡': '্ব',
    '¢': '্ভ',
    '£': '্ভ্র',
    '¤': 'ম্',
    '¥': '্ম',
    '¦': '্ব',
    '§': '্ম',
    '¨': '্য',
    '©': 'র্',
    'ª': '্র',
    '«': '্র',
    '¬': '্ল',
    '­': '্ল',
    '®': 'ষ্',
    '¯': 'স্',
    '°': 'ক্ক',
    '±': 'ক্ট',
    '²': 'ক্ষ্ণ', # shu(kkhno)
    '³': 'ক্ত',
    '´': 'ক্ম',
    'µ': 'ক্র',
    '¶': 'ক্ষ',
    '·': 'ক্স',
    '¸': 'গু',
    '¹': 'জ্ঞ',
    'º': 'গ্দ',
    '»': 'গ্ধ',
    '¼': 'ঙ্ক',
    '½': 'ঙ্গ',
    '¾': 'জ্জ',
    '¿': '্ত্র',
    'À': 'জ্ঝ',
    'Á': 'জ্ঞ',
    'Â': 'ঞ্চ',
    'Ã': 'ঞ্ছ',
    'Ä': 'ঞ্জ',
    'Å': 'ঞ্ঝ',
    'Æ': 'ট্ট',
    'Ç': 'ড্ড',
    'È': 'ণ্ট',
    'É': 'ণ্ঠ',
    'Ê': 'ণ্ড',
    'Ë': 'ত্ত',
    'Ì': 'ত্থ',
    'Í': 'ত্ম',
    'Î': 'ত্র',
    'Ï': 'দ্দ',
    'Ð': '-',
    'Ñ': '-',
    'Ò': '"',
    'Ó': '"',
    'Ô': "'",
    'Õ': "'",
    'Ö': '্র',
    '×': 'দ্ধ',
    'Ø': 'দ্ব',
    'Ù': 'দ্ম',
    'Ú': 'ন্ঠ',
    'Û': 'ন্ড',
    'Ü': 'ন্ধ',
    'Ý': 'ন্স',
    'Þ': 'প্ট',
    'ß': 'প্ত',
    'à': 'প্প',
    'á': 'প্স',
    'â': 'ব্জ',
    'ã': 'ব্দ',
    'ä': 'ব্ধ',
    'å': 'ভ্র',
    'æ': 'ম্ন',
    'ç': 'ম্ফ',
    'è': '্ন',
    'é': 'ল্ক',
    'ê': 'ল্গ',
    'ë': 'ল্ট',
    'ì': 'ল্ড',
    'í': 'ল্প',
    'î': 'ল্ফ',
    'ï': 'শু',
    'ð': 'শ্চ',
    'ñ': 'শ্ছ',
    'ò': 'ষ্ণ',
    'ó': 'ষ্ট',
    'ô': 'ষ্ঠ',
    'õ': 'ষ্ফ',
    'ö': 'স্খ',
    '÷': 'স্ট',
    'ø': 'স্ন', # (sn)eho # †ønØ
    'ù': 'স্ফ',
    'ú': '্প',
    'û': 'হু',
    'ü': 'হৃ',
    'ý': 'হ্ন',
    'þ': 'হ্ম'
}


def _add_compatibility_aliases(table):
    """Also key the table by each entry's single-character NFKC form.

    The map is keyed by the characters a legacy ANSI byte decodes to through
    cp1252 — so ক্র is keyed by 'µ' U+00B5 MICRO SIGN. But a PDF reaches us
    through the font's /ToUnicode, and some SutonnyMJ subsets map that glyph to
    the visually identical 'μ' U+03BC GREEK SMALL LETTER MU instead. The lookup
    then misses and the character passes through untranslated, so `ক্রেতা`
    extracts as `ে μ তা`.

    Only SINGLE-character NFKC forms are aliased. The map also holds keys whose
    NFKC form is a multi-character sequence ('…' -> '...', '™' -> 'TM',
    '¼' -> '1⁄4'); aliasing those would hijack ordinary text that legitimately
    contains a full stop or the letters TM. Existing keys are never overwritten.
    """
    import unicodedata as _ud
    added = set()
    for key, value in list(table.items()):
        folded = _ud.normalize("NFKC", key)
        if len(folded) == len(key) == 1 and folded != key and folded not in table:
            table[folded] = value
            added.add(folded)
    return added


# The characters this project maps that upstream bijoy2unicode does not. Kept
# so the upstream cross-check test can exclude them: diverging here is the
# POINT of the alias, not a defect in our port.
COMPATIBILITY_ALIASES = frozenset(_add_compatibility_aliases(conversionMap))

proConversionMap = {'্্': '্'}

postConversionMap = {
    # Colon with Number/Space
    '০ঃ': '০:',
    '১ঃ': '১:',
    '২ঃ': '২:',
    '৩ঃ': '৩:',
    '৪ঃ': '৪:',
    '৫ঃ': '৫:',
    '৬ঃ': '৬:',
    '৭ঃ': '৭:',
    '৮ঃ': '৮:',
    '৯ঃ': '৯:',
    ' ঃ': ':',
    '\nঃ': '\n:',
    ']ঃ': ']:',
    '\\[ঃ': '\\[:',
    '  ': ' ',
    'অা': 'আ',
    '্‌্‌': '্‌'
}


class Unicode:

    def IsBanglaDigit(self, c):
        if (c >= '০' and c <= '৯'):
            return True
        return False

    def IsBanglaPreKar(self, c):
        if (c == 'ি' or c == 'ৈ' or c == 'ে'):
            return True
        return False

    def IsBanglaPostKar(self, c):
        if (c == 'া' or c == 'ো' or c == 'ৌ' or c == 'ৗ' or c == 'ু' or c == 'ূ' or c == 'ী' or c == 'ৃ'):
            return True
        return False

    def IsBanglaKar(self, c):
        if (self.IsBanglaPreKar(c) or self.IsBanglaPostKar(c)):
            return True
        return False

    def IsBanglaBanjonborno(self, c):
        if (c == 'ক' or c == 'খ' or c == 'গ' or c == 'ঘ' or c == 'ঙ' or c == 'চ' or c == 'ছ' or c == 'জ' or c == 'ঝ' or c == 'ঞ' or c == 'ট' or c == 'ঠ' or c == 'ড' or c == 'ঢ' or c == 'ণ' or c == 'ত' or c == 'থ' or c == 'দ' or c == 'ধ' or c == 'ন' or c == 'প' or c == 'ফ' or c == 'ব' or c == 'ভ' or c == 'ম' or c == 'য' or c == 'র' or c == 'ল' or c == 'শ' or c == 'ষ' or c == 'স' or c == 'হ' or c == 'ড়' or c == 'ঢ়' or c == 'য়' or c == 'ৎ' or c == 'ং' or c == 'ঃ' or c == 'ঁ'):
            return True
        return False

    def IsBanglaSoroborno(self, c):
        if (c == 'অ' or c == 'আ' or c == 'ই' or c == 'ঈ' or c == 'উ' or c == 'ঊ' or c == 'ঋ' or c == 'ঌ' or c == 'এ' or c == 'ঐ' or c == 'ও' or c == 'ঔ'):
            return True
        return False

    def IsBanglaNukta(self, c):
        if (c == 'ঁ'):
            return True
        return False

    def IsBanglaHalant(self, c):
        if (c == '্'):
            return True
        return False

    def IsSpace(self, c):
        if (c == ' ' or c == '\t' or c == '\n' or c == '\r'):
            return True
        return False

    def reArrangeUnicodeConvertedText(self, str):

        #mb_internal_encoding("UTF-8") # force multi-byte UTF-8 encoding

        #global proConversionMap

        #for (i = 0; i < mb_strlen(str); ++i) 
        i = 0
        while i < util.mb_strlen(str):
            #  Change refs
            if (i < (util.mb_strlen(str) - 1) and util.mbCharAt(str, i) == 'র' and self.IsBanglaHalant(util.mbCharAt(str, i + 1)) and self.IsBanglaHalant(util.mbCharAt(str, i - 1))):
                j = 1
                while (True):
                    if (i - j < 0):
                        break
                    
                    if (self.IsBanglaBanjonborno(util.mbCharAt(str, i - j)) and self.IsBanglaHalant(util.mbCharAt(str, i - j - 1))): 
                        j += 2
                    elif (j == 1 and self.IsBanglaKar(util.mbCharAt(str, i - j))):
                        j += 1
                    else:
                        break
                    
                
                temp = util.subString(str, 0, i - j)
                temp += util.mbCharAt(str, i)
                temp += util.mbCharAt(str, i + 1)
                temp += util.subString(str, i - j, i)
                temp += util.subString(str, i + 2, util.mb_strlen(str))
                str = temp
                i += 1
                continue

            i += 1

        str = util.doCharMap(str, proConversionMap)

        #for (i = 0 i < mb_strlen(str) ++i) 
        i=0
        while i<util.mb_strlen(str):
            if (i < util.mb_strlen(str) - 1 and util.mbCharAt(str, i) == 'র' and self.IsBanglaHalant(util.mbCharAt(str, i + 1)) and not self.IsBanglaHalant(util.mbCharAt(str, i - 1)) and self.IsBanglaHalant(util.mbCharAt(str, i + 2))):
                j = 1
                while (True):
                    if (i - j < 0):
                        break
                    
                    if (self.IsBanglaBanjonborno(util.mbCharAt(str, i - j)) and self.IsBanglaHalant(util.mbCharAt(str, i - j - 1))):
                        j += 2
                    elif (j == 1 and self.IsBanglaKar(util.mbCharAt(str, i - j))):
                        j += 1
                    else:
                        break
                    
                
                temp = util.subString(str, 0, i - j)
                temp += util.mbCharAt(str, i)
                temp += util.mbCharAt(str, i + 1)
                temp += util.subString(str, i - j, i)
                temp += util.subString(str, i + 2, util.mb_strlen(str))
                str = temp
                i += 1
                continue
            

            #  for 'Vowel + HALANT + Consonant' it should be 'HALANT + Consonant + Vowel'
            if (i > 0 and util.mbCharAt(str, i) == '\u09CD' and (self.IsBanglaKar(util.mbCharAt(str, i - 1)) or self.IsBanglaNukta(util.mbCharAt(str, i - 1))) and i < util.mb_strlen(str) - 1):
                temp = util.subString(str, 0, i - 1)
                temp += util.mbCharAt(str, i)
                temp += util.mbCharAt(str, i + 1)
                temp += util.mbCharAt(str, i - 1)
                temp += util.subString(str, i + 2, util.mb_strlen(str))
                str = temp
            

            #  for 'RA (\u09B0) + HALANT + Vowel' it should be 'Vowel + RA (\u09B0) + HALANT'
            if (i > 0 and i < util.mb_strlen(str) - 1 and util.mbCharAt(str, i) == '\u09CD' and util.mbCharAt(str, i - 1) == '\u09B0' and util.mbCharAt(str, i - 2) != '\u09CD' and self.IsBanglaKar(util.mbCharAt(str, i + 1))):
                temp = util.subString(str, 0, i - 1)
                temp += util.mbCharAt(str, i + 1)
                temp += util.mbCharAt(str, i - 1)
                temp += util.mbCharAt(str, i)
                temp += util.subString(str, i + 2, util.mb_strlen(str))
                str = temp            

            #  Change pre-kar to post format suitable for unicode
            if (i < util.mb_strlen(str) - 1 and self.IsBanglaPreKar(util.mbCharAt(str, i)) and self.IsSpace(util.mbCharAt(str, i + 1)) == False):
                
                temp = util.subString(str, 0, i)

                j = 1
                while ((i + j) < util.mb_strlen(str) - 1 and self.IsBanglaBanjonborno(util.mbCharAt(str, i + j))):
                    if ((i + j) < util.mb_strlen(str) and self.IsBanglaHalant(util.mbCharAt(str, i + j + 1))):
                        j += 2
                    else:
                        break                    
                
                temp += util.subString(str, i + 1, i + j + 1)

                l = 0
                if (util.mbCharAt(str, i) == 'ে' and util.mbCharAt(str, i + j + 1) == 'া'):
                    temp += "ো"
                    l = 1
                elif (util.mbCharAt(str, i) == 'ে' and util.mbCharAt(str, i + j + 1) == "ৗ"):
                    temp += "ৌ"
                    l = 1
                else:
                    temp += util.mbCharAt(str, i)
                
                temp += util.subString(str, i + j + l + 1, util.mb_strlen(str))
                str = temp
                i += j
            
            #  nukta should be placed after kars
            if (i < util.mb_strlen(str) - 1 and self.IsBanglaNukta(util.mbCharAt(str, i)) and self.IsBanglaPostKar(util.mbCharAt(str, i + 1))):
                temp = util.subString(str, 0, i)
                temp += util.mbCharAt(str, i + 1)
                temp += util.mbCharAt(str, i)
                temp += util.subString(str, i + 2, util.mb_strlen(str))
                str = temp

            i += 1
        return str

    def reArranceUnicodeTextForASCI(self, str):
        
        cY = 0
        i = 0
        
        #for ($i = 0; $i < util.mb_strlen(str); ++$i) 
        while i<util.mb_strlen(str):

            if(i<util.mb_strlen(str) and self.IsBanglaPreKar(util.mbCharAt(str,i))):
                j=1
                while self.IsBanglaBanjonborno(util.mbCharAt(str,i-j)):
                    if (i-j)<0:
                        break
                    if (i-j)<=cY:
                        break
                    if self.IsBanglaHalant(util.mbCharAt(str,i-j-1)):
                        j+=2
                    else:
                        break

                R = util.subString(str,0, i-j)
                R += util.mbCharAt(str,i)
                R += util.subString(str,i-j, i)
                R += util.subString(str,i+1, util.mb_strlen(str))
                
                str = R
                
                cY= i+1
                continue
            
            
            if i<(util.mb_strlen(str)-1) and self.IsBanglaHalant(util.mbCharAt(str,i)) and util.mbCharAt(str,i-1)=='র' and not self.IsBanglaHalant(util.mbCharAt(str,i-2)):
                j=1
                aZ=0

                while True:
                    if self.IsBanglaBanjonborno(util.mbCharAt(str,i+j)) and self.IsBanglaHalant(util.mbCharAt(str,i+j+1)):
                        j+=2

                    elif self.IsBanglaBanjonborno(util.mbCharAt(str,i+j)) and self.IsBanglaPreKar(util.mbCharAt(str,i+j+1)):
                        aZ=1
                        break
                    
                    else:
                        break

                R  = util.subString(str,0, i-1)
                R += util.subString(str, i+j+1, i+j+aZ+1)
                R += util.subString(str, i+1, i+j+1)
                R += util.mbCharAt(str, i-1)
                R += util.mbCharAt(str, i)
                R += util.subString(str, i+j+aZ+1, util.mb_strlen(str))
                
                str = R
                
                i+=(j+aZ)
                cY=i+1
                continue

            i += 1
        return str

    # main conversion def
    def convertBijoyToUnicode(self, srcString):
        if not srcString:
            return srcString

        srcString = util.doCharMap(srcString, preConversionMap)
        srcString = util.doCharMap(srcString, conversionMap)
        
        srcString = self.reArrangeUnicodeConvertedText(srcString)
        srcString = util.doCharMap(srcString, postConversionMap)
        return srcString

    def convertUnicodeToBijoy(self, srcString):
        if not srcString:
            return srcString

        main_char = {
            "।"   :   "|", 	"‘"   :   "Ô", 	"’"   :   "Õ", 
            "“"   :   "Ò", 	"”"   :   "Ó", 	"্র্য"   :   "ª¨", 
            "ম্প্র"   :   "¤cÖ", 	"র‌্য"   :   "i¨", 	"ক্ষ্ম"   :   "²", 
            "ক্ক"   :   "°", 	"ক্ট"   :   "±", 	"ক্ত"   :   "³", 
            "ক্ব"   :   "K¡", 	"স্ক্র"   :   "¯Œ", 	"ক্র"   :   "µ", 
            "ক্ল"   :   "K¬", 	"ক্ষ"   :   "¶", 	"ক্স"   :   "·", 
            "গু"   :   "¸", 	"গ্ধ"   :   "»", 	"গ্ন"   :   "Mœ", 
            "গ্ম"   :   "M¥", 	"গ্ল"   :   "M­", 	"গ্রু"   :   "Mªy", 
            "ঙ্ক"   :   "¼", 	"ঙ্ক্ষ"   :   "•¶", 	"ঙ্খ"   :   "•L", 
            "ঙ্গ"   :   "½", 	"ঙ্ঘ"   :   "•N", 	"চ্ছ্ব"   :   "”Q¡", 
            "চ্চ"   :   "”P", 	"চ্ছ"   :   "”Q", 	"চ্ঞ"   :   "”T", 
            "জ্জ্ব"   :   "¾¡", 	"জ্জ"   :   "¾", 	"জ্ঝ"   :   "À", 
            "জ্ঞ"   :   "Á", 	"জ্ব"   :   "R¡", 	"ঞ্চ"   :   "Â", 
            "ঞ্ছ"   :   "Ã", 	"ঞ্জ"   :   "Ä", 	"ঞ্ঝ"   :   "Å", 
            "ট্ট"   :   "Æ", 	"ট্ব"   :   "U¡", 	"ট্ম"   :   "U¥", 
            "ড্ড"   :   "Ç", 	"ণ্ট"   :   "È", 	"ণ্ঠ"   :   "É", 
            "ন্স"   :   "Ý", 	"ণ্ড"   :   "Ê", 	"ন্তু"   :   "š‘", 
            "ণ্ব"   :   "Y^", 	"ত্ত্ব"   :   "Ë¡", 	"ত্ত"   :   "Ë", 
            "ত্থ"   :   "Ì", 	"ত্ন"   :   "Zœ", 	"ত্ম"   :   "Z¥", 
            "ন্ত্ব"   :   "š—¡", 	"ত্ব"   :   "Z¡", 	"থ্ব"   :   "_¡", 
            "দ্গ"   :   "˜M", 	"দ্ঘ"   :   "˜N", 	"দ্দ"   :   "Ï", 
            "দ্ধ"   :   "×", 	"দ্ব"   :   "˜¡", 	"দ্ব"   :   "Ø", 
            "দ্ভ"   :   "™¢", 	"দ্ম"   :   "Ù", 	"দ্রু"   :   "`ª“", 
            "ধ্ব"   :   "aŸ", 	"ধ্ম"   :   "a¥", 	"ন্ট"   :   "›U", 
            "ন্ঠ"   :   "Ú", 	"ন্ড"   :   "Û", 	"ন্ত্র"   :   "š¿", 
            "ন্ত"   :   "š—", 	"স্ত্র"   :   "¯¿", 	"ত্র"   :   "Î", 
            "ন্থ"   :   "š’", 	"ন্দ"   :   "›`", 	"ন্দ্ব"   :   "›Ø", 
            "ন্ধ"   :   "Ü", 	"ন্ন"   :   "bœ", 	"ন্ব"   :   "š^", 
            "ন্ম"   :   "b¥", 	"প্ট"   :   "Þ", 	"প্ত"   :   "ß", 
            "প্ন"   :   "cœ", 	"প্প"   :   "à", 	"প্ল"   :   "c­", 
            "প্স"   :   "á", 	"ফ্ল"   :   "d¬", 	"ব্জ"   :   "â", 
            "ব্দ"   :   "ã", 	"ব্ধ"   :   "ä", 	"ব্ব"   :   "eŸ", 
            "ব্ল"   :   "e­", 	"ভ্র"   :   "å", 	"ম্ন"   :   "gœ", 
            "ম্প"   :   "¤ú", 	"ম্ফ"   :   "ç", 	"ম্ব"   :   "¤^", 
            "ম্ভ"   :   "¤¢", 	"ম্ভ্র"   :   "¤£", 	"ম্ম"   :   "¤§", 
            "ম্ল"   :   "¤­", 	"্র"   :   "ª", 	"রু"   :   "i“", 
            "রূ"   :   "iƒ", 	"ল্ক"   :   "é", 	"ল্গ"   :   "ê", 
            "ল্ট"   :   "ë", 	"ল্ড"   :   "ì", 	"ল্প"   :   "í", 
            "ল্ফ"   :   "î", 	"ল্ব"   :   "j¦", 	"ল্ম"   :   "j¥", 
            "ল্ল"   :   "j­", 	"শু"   :   "ï", 	"শ্চ"   :   "ð", 
            "শ্ন"   :   "kœ", 	"শ্ব"   :   "k¦", 	"শ্ম"   :   "k¥", 
            "শ্ল"   :   "k­", 	"ষ্ক"   :   "®‹", 	"ষ্ক্র"   :   "®Œ", 
            "ষ্ট"   :   "ó", 	"ষ্ঠ"   :   "ô", 	"ষ্ণ"   :   "ò", 
            "ষ্প"   :   "®ú", 	"ষ্ফ"   :   "õ", 	"ষ্ম"   :   "®§", 
            "স্ক"   :   "¯‹", 	"স্ট"   :   "÷", 	"স্খ"   :   "ö", 
            "স্ত"   :   "¯—", 	"স্তু"   :   "¯‘", 	"স্থ"   :   "¯’", 
            "স্ন"   :   "mœ", 	"স্প"   :   "¯ú", 	"স্ফ"   :   "ù", 
            "স্ব"   :   "¯^", 	"স্ম"   :   "¯§", 	"স্ল"   :   "¯­", 
            "হু"   :   "û", 	"হ্ণ"   :   "nè", 	"হ্ব"   :   "nŸ", 
            "হ্ন"   :   "ý", 	"হ্ম"   :   "þ", 	"হ্ল"   :   "n¬", 
            "হৃ"   :   "ü", 	"র্"   :   "©", 	"্র"   :   "«", 
            "্য"   :   "¨", 	"্"   :   "&", 	"আ"   :   "Av", 
            "অ"   :   "A", 	"ই"   :   "B", 	"ঈ"   :   "C", 
            "উ"   :   "D", 	"ঊ"   :   "E", 	"ঋ"   :   "F", 
            "এ"   :   "G", 	"ঐ"   :   "H", 	"ও"   :   "I", 
            "ঔ"   :   "J", 	"ক"   :   "K", 	"খ"   :   "L", 
            "গ"   :   "M", 	"ঘ"   :   "N", 	"ঙ"   :   "O", 
            "চ"   :   "P", 	"ছ"   :   "Q", 	"জ"   :   "R", 
            "ঝ"   :   "S", 	"ঞ"   :   "T", 	"ট"   :   "U", 
            "ঠ"   :   "V", 	"ড"   :   "W", 	"ঢ"   :   "X", 
            "ণ"   :   "Y", 	"ত"   :   "Z", 	"থ"   :   "_", 
            "দ"   :   "`", 	"ধ"   :   "a", 	"ন"   :   "b", 
            "প"   :   "c", 	"ফ"   :   "d", 	"ব"   :   "e", 
            "ভ"   :   "f", 	"ম"   :   "g", 	"য"   :   "h", 
            "র"   :   "i", 	"ল"   :   "j", 	"শ"   :   "k", 
            "ষ"   :   "l", 	"স"   :   "m", 	"হ"   :   "n", 
            "ড়"   :   "o", 	"ঢ়"   :   "p", 	"য়"   :   "q", 
            "ৎ"   :   "r", 	"০"   :   "0", 	"১"   :   "1", 
            "২"   :   "2", 	"৩"   :   "3", 	"৪"   :   "4", 
            "৫"   :   "5", 	"৬"   :   "6", 	"৭"   :   "7", 
            "৮"   :   "8", 	"৯"   :   "9", 	"া"   :   "v", 
            "ি"   :   "w", 	"ী"   :   "x", 	"ু"   :   "y", 
            "ূ"   :   "~", 	"ৃ"   :   "…", 	"ে"   :   "‡", 
            "ৈ"   :   "‰", 	"ৗ"   :   "Š", 	"ং"   :   "s", 
            "ঃ"   :   "t", 	"ঁ"   :   "u"
        }

        pattern = 'ো'
        replacement = 'ো'
        srcString = util.preg_replace(pattern, replacement, srcString)
	
        pattern = 'ৌ'
        replacement = 'ৌ'
        srcString = util.preg_replace(pattern, replacement, srcString)

        # make correction
        srcString = self.reArranceUnicodeTextForASCI(srcString)

        #inv_conversionMap = {v: k for k, v in conversionMap.items()}
        srcString = util.doCharMap(srcString, main_char)
        
        return srcString

    def __init__(self):
        pass
    #def __init__(self):
    #    self = self


# Pre-compile the four module-level conversion maps once (see _do_char_map).
for _m in (preConversionMap, conversionMap, proConversionMap, postConversionMap):
    _CHAR_MAP_STEPS[id(_m)] = _compile_char_map(_m)


# --------------------------------------------------------------------------- #
# Project decoder: walk the PDF spans and convert only Bijoy-font runs.
# --------------------------------------------------------------------------- #
# Font emits U+00FF for the conjunct glyph; canonical Bijoy byte is U+00B6.
_PRE_FIX = str.maketrans({"\u00ff": "\u00b6"})
# Unicode line/para separators -> newline. chr() is used deliberately: literal
# separator characters get silently stripped when this source file is written.
_POST_FIX = {chr(0x2028): "\n", chr(0x2029): "\n"}

# Font-specific glyph quirks. Some SutonnyMJ builds (e.g. the forms.gov.bd
# e-citizen forms) emit a few clusters at code points that differ from canonical
# Bijoy. Scoped to the font name so canonical docs are untouched -- in particular
# U+00CD is a genuine \u09a4\u09cd\u09ae glyph in other Bijoy fonts (conversionMap['\u00cd'] = '\u09a4\u09cd\u09ae'),
# so remapping it globally would corrupt them.
#   U+00CD -> U+2014  ('\u2014', conversionMap -> '\u09cd\u09a4'); this build uses \u00cd where
#                     canonical Bijoy uses \u2014 for the \u09b8\u09cd\u09a4/\u09a8\u09cd\u09a4 continuation.
#   U+2212 -> U+00AD  ('\u00ad', conversionMap -> '\u09cd\u09b2'); MINUS SIGN stands in for the
#                     la-phala glyph that canonical Bijoy encodes at U+00AC/U+00AD.
_SUTONNY_QUIRKS = str.maketrans({"\u00cd": "\u2014", "\u2212": "\u00ad"})

_REPH = "\u00a9"                      # Bijoy reph byte; conversionMap -> \u09b0\u09cd (RA+HASANT)
_REPH_SKIP = frozenset(" \t\r\n" + _REPH)  # bytes a reph is never moved across
# Post-base / below-base kar bytes that render AFTER the consonant and thus sit
# between the base and a following reph in visual order (\u09be \u09c0 \u09c1 \u09c2 \u09c3 \u09d7). The reph must
# hop over these to reach the consonant it belongs before. Pre-base kars (\u09bf \u09c7 \u09c8)
# render to the LEFT of the base and never fall between base and reph, so they are
# intentionally excluded.
_BIJOY_POST_KARS = frozenset("vxyz~") | {
    "\u201c", "\u2013",            # \u09c1-kar variants (\u201c, \u2013)
    "\u0192", "\u201a",            # \u09c2-kar variants (\u0192, \u201a)
    "\u201e", "\u2026",            # \u09c3-kar variants (\u201e, \u2026)
    "\u0160",                      # \u09d7 (au length mark)
}

_converter = None  # lazily initialised; only this path needs the converter


def _get_converter():
    global _converter
    if _converter is None:
        _converter = Unicode()
    return _converter


def _is_sutonny(font):
    return "sutonny" in font.lower()


def _reph_visual_to_logical(text):
    """Move each reph (\u00a9) before the consonant it sits on.

    PDF text extracts in *visual* order, where reph renders after its base
    (\u09ac\u09b0\u09cd\u09a4\u09ae\u09be\u09a8 -> `eZ\u00a9gvb` = \u09ac\u00b7\u09a4\u00b7\u00a9\u00b7\u09ae). The vendored converter expects *logical*
    Bijoy order (reph before its base, `e\u00a9Zgvb`) and only ever sees logical text
    from .txt input, so it never reorders this case -- leaving \u09b0\u09cd stranded after
    the wrong consonant. Swapping each \u00a9 with the byte before it restores logical
    order. NOTE: handles reph on a single base byte (the only case these forms
    use); reph sitting on a *two-byte* conjunct (e.g. \u09b8\u09cd\u09a4 = `\u00af\u2014`) is not split
    correctly -- a known, currently-unexercised edge.
    """
    if _REPH not in text:
        return text
    chars = list(text)
    i = 0
    while i < len(chars):
        if chars[i] != _REPH:
            i += 1
            continue
        # Hop left over any post-base kar bytes (ৃ ী া ...) so the reph lands
        # before the CONSONANT it sits on, not between the consonant and its kar.
        # e.g. visual `KZ…©K` (ক ত ৃ র্ ক) -> `K©Z…K` -> কর্তৃক, where the old
        # single-step swap produced `KZ©…K` -> কতৃর্ক.
        j = i - 1
        while j >= 0 and chars[j] in _BIJOY_POST_KARS:
            j -= 1
        if j >= 0 and chars[j] not in _REPH_SKIP:
            reph = chars.pop(i)
            chars.insert(j, reph)   # positions > i are unchanged (pop@i, insert@j<=i)
        i += 1
    return "".join(chars)


def bijoy_to_unicode(text, font=""):
    """Convert one Bijoy/ANSI string to Unicode, applying the local fixes.

    `font` is the span's PDF base-font name; it scopes the font-specific glyph
    quirks (`_SUTONNY_QUIRKS`). The reph reorder is applied for every Bijoy span,
    since visual-order reph is a property of PDF extraction, not of one font.
    """
    text = text.translate(_PRE_FIX)
    if _is_sutonny(font):
        text = text.translate(_SUTONNY_QUIRKS)
    text = _reph_visual_to_logical(text)
    out = _get_converter().convertBijoyToUnicode(text)
    for src, dst in _POST_FIX.items():
        out = out.replace(src, dst)
    return out


def decode_bijoy(doc, reorder_unicode=False):
    """Convert per text-span and return the reassembled, NFC-normalized text.

    `reorder_unicode` is set by the MIXED-encoding path: the caller has already
    repaired any Type0 Unicode-Bangla subsets' /ToUnicode, so those spans now
    extract as correct-but-visual-order Unicode and need a visual->logical
    reorder + PUA strip (the same fix the Type0 path applies). When False
    (the default, pure-Bijoy docs) non-Bijoy spans are kept verbatim as before.
    """
    log.info("  converting Bijoy spans via inlined bijoy2unicode (MPL-2.0) + local fixes")
    pages = []
    for pno in range(doc.page_count):
        lines = []
        for blk in doc[pno].get_text("dict").get("blocks", []):
            for line in blk.get("lines", []):
                buf = []
                for span in line.get("spans", []):
                    text = span.get("text", "")
                    font = span.get("font", "")
                    kind, _ = font_kind(font)
                    if kind == "bijoy":
                        buf.append(bijoy_to_unicode(text, font))
                    elif kind == "unicode-bangla" and reorder_unicode:
                        buf.append(_strip_pua(_reorder(text)))
                    else:
                        buf.append(text)
                joined = "".join(buf)
                if joined.strip():
                    lines.append(joined)
        pages.append(unicodedata.normalize("NFC", "\n".join(lines)))
    return "\n\n".join(pages)
