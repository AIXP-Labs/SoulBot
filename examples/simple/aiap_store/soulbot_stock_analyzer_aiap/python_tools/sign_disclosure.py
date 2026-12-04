#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sign_disclosure.py — COSE_Sign1 (RFC 9052) + Ed25519 signing for exported stock reports.

WHAT THIS TOOL CLAIMS, EXACTLY
------------------------------
It produces a *self-attested* COSE_Sign1 signature over a disclosure statement that
binds the AI-content declaration to the SHA-256 of the exported report body.
It does **NOT** produce a C2PA-conformant manifest and it is **NOT** anchored in any
recognised trust list or certificate chain. The resulting
``ai_content_disclosure.status`` value says so in words:

    self_attested_cose_sign1_ed25519_not_c2pa_conformant

Claiming more than this would be a false compliance claim (Axiom 0 breach).

DEPENDENCIES — HONEST DECLARATION
---------------------------------
This tool has exactly **one** third-party dependency:

    cryptography  (used ONLY for Ed25519 keygen / sign / verify)

Everything else is pure Python standard library, on purpose:
  * the CBOR encoder/decoder below is a hand-written minimal *deterministic*
    implementation (RFC 8949 Section 4.2.1 core deterministic encoding), not a
    third-party CBOR package;
  * the YAML front-matter reader/writer below is a deliberately narrow subset
    handler (see _FrontMatter) that only understands the block shape this tool
    itself emits — it is NOT a general YAML parser and must not be used as one.

HONEST DEGRADATION
------------------
If ``cryptography`` is not importable, this tool does NOT fabricate a signature.
It writes the metadata-only disclosure, keeps the OLD status value
``metadata_declared_not_cbor_signed``, and records a machine-readable
``degradation`` object stating the reason. Exit code is 0 for ``--sign`` (the
report is still validly disclosed, just unsigned) and 3 for ``--verify``
(verification cannot be performed).

SIGNED BYTE RANGE (why this is spelled out)
-------------------------------------------
The front matter that carries the signature is itself part of the report file.
If the signed object were defined as "SHA-256 of the exported report bytes"
without qualification, the digest would cover the signature that does not yet
exist when it is computed, and ``--verify`` could never succeed — it would
degrade into "everything always fails". So the covered range is defined
explicitly and recorded inside the front matter:

    scope  = markdown_body_after_front_matter
    start  = first byte after the newline that terminates the closing '---' line
    end    = last byte of the file
    digest = SHA-256 over exactly those bytes, lowercase hex

``--verify`` recomputes that digest from the file on disk, checks it against the
digest inside the signed COSE payload, and then verifies the Ed25519 signature.
Any edit to the report body changes the digest and the verification fails.

KEY MATERIAL
------------
Private key lives OUTSIDE the package at ``~/.soulbot/stock_signing_ed25519.key``
(override with --key-file). It is created on first use with
``os.open(O_CREAT|O_EXCL|O_WRONLY, 0o600)``, so the restrictive mode is applied
at creation time instead of by a later chmod, leaving no window in which the key
exists with the default mode. That mode is real access control on POSIX only: on
Windows the call succeeds but mode bits do not express access control, the key
reads back as st_mode 0o100666, and its effective protection is the ACL inherited
from the user profile directory -- so do not describe it as "protected by 0600".
It is never written inside the package and must never be committed.

USAGE
-----
    python -X utf8 sign_disclosure.py --sign   --report-file REPORT.md
    python -X utf8 sign_disclosure.py --verify --report-file REPORT.md
    python -X utf8 sign_disclosure.py --show-key
"""

from __future__ import annotations

import argparse
import base64
import datetime as _dt
import hashlib
import json
import os
import stat
import sys
from pathlib import Path

# --------------------------------------------------------------------------
# Constants — the disclosure vocabulary. Keep in sync with:
#   main.aisop.json      :: ai_content_disclosure_template
#   features.aisop.json  :: ai_content_disclosure_template
#   agent_card.json      :: safety_card.ai_content_disclosure
# --------------------------------------------------------------------------

TOOL_VERSION = "2.4.0"

CLAIM_GENERATOR = "SoulBot-StockAnalyzer/2.4.0"

# C2PA vocabulary. c2pa.actions.v2 is the assertion label (v1 'c2pa.actions' is
# deprecated in C2PA 2.x); c2pa.created is the action recorded inside it.
C2PA_ASSERTION = "c2pa.actions.v2"
C2PA_ACTION = "c2pa.created"

# Full IPTC IRI, not the bare token — the bare token is ambiguous outside the
# IPTC NewsCodes context.
IPTC_DIGITAL_SOURCE_TYPE = (
    "http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia"
)

ART50_2_IN_FORCE_SINCE = "2026-08-02"

# Status values. SIGNED is the truthful post-signing value; UNSIGNED is retained
# verbatim for the honest-degradation path and for historical records.
STATUS_SIGNED = "self_attested_cose_sign1_ed25519_not_c2pa_conformant"
STATUS_UNSIGNED = "metadata_declared_not_cbor_signed"

# COSE algorithm. RFC 9864 assigns -19 to the fully-specified Ed25519 algorithm.
# The older multi-purpose EdDSA (-8) is marked Deprecated in the IANA COSE
# Algorithms registry, so new signatures use -19.
COSE_ALG_ED25519 = -19
COSE_ALG_LABEL = "Ed25519"
COSE_HDR_ALG = 1
COSE_HDR_KID = 4
COSE_SIGN1_TAG = 18

SIGNED_SCOPE = "markdown_body_after_front_matter"

DEFAULT_KEY_PATH = Path.home() / ".soulbot" / "stock_signing_ed25519.key"

FM_DELIM = "---"


# --------------------------------------------------------------------------
# Minimal deterministic CBOR (RFC 8949 Section 4.2.1). Pure stdlib, no package.
# Supported subset: unsigned/negative int, byte string, text string, array,
# map, bool, null, tag. That is exactly what COSE_Sign1 needs.
# --------------------------------------------------------------------------


def _cbor_head(major: int, value: int) -> bytes:
    if value < 0:
        raise ValueError("cbor head length must be non-negative")
    if value < 24:
        return bytes([(major << 5) | value])
    if value < 0x100:
        return bytes([(major << 5) | 24, value])
    if value < 0x10000:
        return bytes([(major << 5) | 25]) + value.to_bytes(2, "big")
    if value < 0x100000000:
        return bytes([(major << 5) | 26]) + value.to_bytes(4, "big")
    return bytes([(major << 5) | 27]) + value.to_bytes(8, "big")


class CBORTag:
    __slots__ = ("tag", "value")

    def __init__(self, tag: int, value):
        self.tag = tag
        self.value = value


def cbor_encode(obj) -> bytes:
    """Deterministic CBOR encoding.

    Determinism rules applied: shortest-form integer heads, definite lengths
    only, and map keys sorted bytewise-lexicographically by their *encoded*
    form (RFC 8949 Section 4.2.1).
    """
    if obj is True:
        return b"\xf5"
    if obj is False:
        return b"\xf4"
    if obj is None:
        return b"\xf6"
    if isinstance(obj, CBORTag):
        return _cbor_head(6, obj.tag) + cbor_encode(obj.value)
    if isinstance(obj, int):
        if obj >= 0:
            return _cbor_head(0, obj)
        return _cbor_head(1, -obj - 1)
    if isinstance(obj, (bytes, bytearray)):
        b = bytes(obj)
        return _cbor_head(2, len(b)) + b
    if isinstance(obj, str):
        b = obj.encode("utf-8")
        return _cbor_head(3, len(b)) + b
    if isinstance(obj, (list, tuple)):
        return _cbor_head(4, len(obj)) + b"".join(cbor_encode(x) for x in obj)
    if isinstance(obj, dict):
        pairs = [(cbor_encode(k), cbor_encode(v)) for k, v in obj.items()]
        pairs.sort(key=lambda kv: kv[0])
        return _cbor_head(5, len(pairs)) + b"".join(k + v for k, v in pairs)
    raise TypeError("unsupported CBOR type: %r" % type(obj).__name__)


def _cbor_read_head(buf: bytes, i: int):
    ib = buf[i]
    major, ai = ib >> 5, ib & 0x1F
    i += 1
    if ai < 24:
        return major, ai, i
    if ai == 24:
        return major, buf[i], i + 1
    if ai == 25:
        return major, int.from_bytes(buf[i:i + 2], "big"), i + 2
    if ai == 26:
        return major, int.from_bytes(buf[i:i + 4], "big"), i + 4
    if ai == 27:
        return major, int.from_bytes(buf[i:i + 8], "big"), i + 8
    raise ValueError("indefinite-length or reserved CBOR item not supported")


def _cbor_decode_at(buf: bytes, i: int):
    major, val, i = _cbor_read_head(buf, i)
    if major == 0:
        return val, i
    if major == 1:
        return -val - 1, i
    if major == 2:
        return buf[i:i + val], i + val
    if major == 3:
        return buf[i:i + val].decode("utf-8"), i + val
    if major == 4:
        out = []
        for _ in range(val):
            item, i = _cbor_decode_at(buf, i)
            out.append(item)
        return out, i
    if major == 5:
        out = {}
        for _ in range(val):
            k, i = _cbor_decode_at(buf, i)
            v, i = _cbor_decode_at(buf, i)
            out[k] = v
        return out, i
    if major == 6:
        inner, i = _cbor_decode_at(buf, i)
        return CBORTag(val, inner), i
    if major == 7:
        if val == 20:
            return False, i
        if val == 21:
            return True, i
        if val == 22:
            return None, i
        raise ValueError("unsupported CBOR simple value %d" % val)
    raise ValueError("unsupported CBOR major type %d" % major)


def cbor_decode(buf: bytes):
    value, i = _cbor_decode_at(buf, 0)
    if i != len(buf):
        raise ValueError("trailing bytes after CBOR item")
    return value


# --------------------------------------------------------------------------
# base64url without padding
# --------------------------------------------------------------------------


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def b64u_decode(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


# --------------------------------------------------------------------------
# Narrow YAML front-matter handling.
# SCOPE WARNING: this understands ONLY the block this tool emits — a top-level
# key 'ai_content_disclosure' whose value is a nested mapping of scalars,
# two-space indented. It is not a YAML parser. Anything else is passed through
# untouched or rejected.
# --------------------------------------------------------------------------


class _FrontMatter:
    @staticmethod
    def split(text: str):
        """Return (front_matter_text_or_None, body_text, body_start_offset_chars)."""
        if not text.startswith(FM_DELIM + "\n") and not text.startswith(FM_DELIM + "\r\n"):
            return None, text, 0
        nl = text.index("\n") + 1
        end = text.find("\n" + FM_DELIM, nl - 1)
        if end == -1:
            return None, text, 0
        after = text.find("\n", end + 1)
        if after == -1:
            return text[:], "", len(text)
        fm = text[nl:end + 1]
        body_start = after + 1
        return fm, text[body_start:], body_start

    @staticmethod
    def parse(fm_text: str) -> dict:
        root: dict = {}
        stack = [(-1, root)]
        for raw in fm_text.splitlines():
            if not raw.strip() or raw.lstrip().startswith("#"):
                continue
            indent = len(raw) - len(raw.lstrip(" "))
            line = raw.strip()
            if ":" not in line:
                continue
            key, _, val = line.partition(":")
            key, val = key.strip(), val.strip()
            while stack and stack[-1][0] >= indent:
                stack.pop()
            parent = stack[-1][1]
            if val == "":
                node: dict = {}
                parent[key] = node
                stack.append((indent, node))
            else:
                parent[key] = _FrontMatter._scalar(val)
        return root

    @staticmethod
    def _scalar(val: str):
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
            return val[1:-1]
        if val == "true":
            return True
        if val == "false":
            return False
        if val == "null" or val == "~":
            return None
        try:
            return int(val)
        except ValueError:
            return val

    @staticmethod
    def dump(obj: dict, indent: int = 0) -> str:
        out = []
        pad = " " * indent
        for k, v in obj.items():
            if isinstance(v, dict):
                out.append("%s%s:" % (pad, k))
                out.append(_FrontMatter.dump(v, indent + 2))
            elif isinstance(v, bool):
                out.append("%s%s: %s" % (pad, k, "true" if v else "false"))
            elif v is None:
                out.append("%s%s: null" % (pad, k))
            elif isinstance(v, int):
                out.append("%s%s: %d" % (pad, k, v))
            else:
                out.append("%s%s: %s" % (pad, k, _FrontMatter._quote(str(v))))
        return "\n".join(out)

    @staticmethod
    def _quote(s: str) -> str:
        if s == "" or any(c in s for c in ":#{}[],&*?|<>=!%@`\"'") or s != s.strip():
            return "'" + s.replace("'", "''") + "'"
        if s in ("true", "false", "null", "~"):
            return "'" + s + "'"
        try:
            int(s)
            return "'" + s + "'"
        except ValueError:
            return s


# --------------------------------------------------------------------------
# Ed25519 key handling (the single third-party dependency lives here)
# --------------------------------------------------------------------------


def _load_crypto():
    """Import cryptography. Return (module_bundle, None) or (None, reason)."""
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PrivateKey,
            Ed25519PublicKey,
        )
        from cryptography.exceptions import InvalidSignature
    except Exception as exc:  # pragma: no cover - exercised only when absent
        return None, "cryptography import failed: %s" % exc
    return {
        "serialization": serialization,
        "Ed25519PrivateKey": Ed25519PrivateKey,
        "Ed25519PublicKey": Ed25519PublicKey,
        "InvalidSignature": InvalidSignature,
    }, None


def load_or_create_key(crypto, key_path: Path):
    """Load the Ed25519 private key, generating it on first use.

    The key is stored raw (32 bytes) outside the package. Never inside the repo.
    """
    key_path = Path(key_path).expanduser()
    created = False
    if key_path.exists():
        raw = key_path.read_bytes()
        if len(raw) != 32:
            raise SystemExit(
                "KEY_MALFORMED: %s is %d bytes, expected a raw 32-byte Ed25519 seed"
                % (key_path, len(raw))
            )
        priv = crypto["Ed25519PrivateKey"].from_private_bytes(raw)
    else:
        key_path.parent.mkdir(parents=True, exist_ok=True)
        priv = crypto["Ed25519PrivateKey"].generate()
        raw = priv.private_bytes(
            encoding=crypto["serialization"].Encoding.Raw,
            format=crypto["serialization"].PrivateFormat.Raw,
            encryption_algorithm=crypto["serialization"].NoEncryption(),
        )
        # Create the key with O_CREAT|O_EXCL and a restrictive mode in a single
        # call. Writing the bytes first and chmod-ing afterwards leaves a window
        # in which the key exists with the process default mode; O_EXCL also
        # refuses to clobber a key that appeared after the exists() check above.
        fd = os.open(
            key_path,
            os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0),
            stat.S_IRUSR | stat.S_IWUSR,
        )
        # HONEST PLATFORM NOTE: the 0o600 mode argument is real access control on
        # POSIX only. On Windows the call succeeds and raises nothing, but mode
        # bits do not express access control there: the key reads back as st_mode
        # 0o100666 and its effective protection is the ACL inherited from the user
        # profile directory. Never claim the key is "protected by 0600".
        try:
            written = 0
            while written < len(raw):
                written += os.write(fd, raw[written:])
        finally:
            os.close(fd)
        created = True
    pub_raw = priv.public_key().public_bytes(
        encoding=crypto["serialization"].Encoding.Raw,
        format=crypto["serialization"].PublicFormat.Raw,
    )
    return priv, pub_raw, created


def kid_for(pub_raw: bytes) -> str:
    return hashlib.sha256(pub_raw).hexdigest()[:16]


# --------------------------------------------------------------------------
# COSE_Sign1
# --------------------------------------------------------------------------


def build_payload_map(content_sha256: str, generated_at: str,
                      claim_generator: str) -> dict:
    """The disclosure statement that actually gets signed.

    It carries the properly-named C2PA assertion, the digitalSourceType IRI, the
    claim generator, the timestamp, and the digest of the covered report bytes.
    """
    return {
        "c2pa_action": C2PA_ACTION,
        "c2pa_assertion": C2PA_ASSERTION,
        "c2pa_software_agent": claim_generator,
        "claim_generator": claim_generator,
        "content_sha256": content_sha256,
        "digitalSourceType": IPTC_DIGITAL_SOURCE_TYPE,
        "generated_at": generated_at,
        "signed_scope": SIGNED_SCOPE,
        "status": STATUS_SIGNED,
    }


def cose_sign1(priv, payload_map: dict, kid: str) -> bytes:
    protected_map = {COSE_HDR_ALG: COSE_ALG_ED25519}
    protected_bstr = cbor_encode(protected_map)
    payload_bstr = cbor_encode(payload_map)
    sig_structure = ["Signature1", protected_bstr, b"", payload_bstr]
    to_be_signed = cbor_encode(sig_structure)
    signature = priv.sign(to_be_signed)
    unprotected = {COSE_HDR_KID: kid.encode("ascii")}
    msg = [protected_bstr, unprotected, payload_bstr, signature]
    return cbor_encode(CBORTag(COSE_SIGN1_TAG, msg))


def cose_verify(crypto, pub_raw: bytes, cose_bytes: bytes):
    """Return (ok, payload_map_or_None, reason)."""
    try:
        obj = cbor_decode(cose_bytes)
    except Exception as exc:
        return False, None, "COSE_DECODE_FAILED: %s" % exc
    if isinstance(obj, CBORTag):
        if obj.tag != COSE_SIGN1_TAG:
            return False, None, "COSE_TAG_MISMATCH: expected 18, got %d" % obj.tag
        msg = obj.value
    else:
        msg = obj
    if not isinstance(msg, list) or len(msg) != 4:
        return False, None, "COSE_SHAPE_INVALID: expected 4-element COSE_Sign1"
    protected_bstr, _unprotected, payload_bstr, signature = msg
    try:
        protected_map = cbor_decode(protected_bstr)
    except Exception as exc:
        return False, None, "COSE_PROTECTED_INVALID: %s" % exc
    alg = protected_map.get(COSE_HDR_ALG)
    if alg != COSE_ALG_ED25519:
        return False, None, "COSE_ALG_MISMATCH: expected %d (Ed25519), got %r" % (
            COSE_ALG_ED25519, alg)
    to_be_signed = cbor_encode(["Signature1", protected_bstr, b"", payload_bstr])
    pub = crypto["Ed25519PublicKey"].from_public_bytes(pub_raw)
    try:
        pub.verify(signature, to_be_signed)
    except crypto["InvalidSignature"]:
        return False, None, "SIGNATURE_INVALID: Ed25519 verification failed"
    except Exception as exc:
        return False, None, "SIGNATURE_VERIFY_ERROR: %s" % exc
    try:
        payload_map = cbor_decode(payload_bstr)
    except Exception as exc:
        return False, None, "COSE_PAYLOAD_INVALID: %s" % exc
    return True, payload_map, "OK"


# --------------------------------------------------------------------------
# Report I/O
# --------------------------------------------------------------------------


def _now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z")


def _read_report(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _body_digest(body: str):
    raw = body.encode("utf-8")
    return hashlib.sha256(raw).hexdigest(), len(raw)


def _disclosure_common(claim_generator: str, generated_at: str) -> dict:
    return {
        "is_ai_generated": True,
        "disclosure_standard": "EU_AI_Act_Art50",
        "machine_readable": True,
        "c2pa_assertion": C2PA_ASSERTION,
        "c2pa_action": C2PA_ACTION,
        "c2pa_software_agent": claim_generator,
        "claim_generator": claim_generator,
        "iptc_digital_source_type": IPTC_DIGITAL_SOURCE_TYPE,
        "art50_2_in_force_since": ART50_2_IN_FORCE_SINCE,
        "generated_at": generated_at,
    }


def do_sign(args) -> int:
    report_path = Path(args.report_file)
    if not report_path.is_file():
        print(json.dumps({"status": "error", "reason": "REPORT_NOT_FOUND",
                          "path": str(report_path)}, ensure_ascii=False))
        return 2

    text = _read_report(report_path)
    _old_fm, body, _off = _FrontMatter.split(text)
    content_sha256, covered_bytes = _body_digest(body)
    generated_at = args.generated_at or _now_iso()
    claim_generator = args.claim_generator

    crypto, reason = _load_crypto()
    disclosure = _disclosure_common(claim_generator, generated_at)

    if crypto is None:
        # HONEST DEGRADATION — no key, no signature, no upgraded status.
        disclosure["status"] = STATUS_UNSIGNED
        disclosure["degradation"] = {
            "signed": False,
            "reason_code": "CRYPTOGRAPHY_UNAVAILABLE",
            "reason": reason,
            "effect": ("Ed25519 signing is unavailable, so no COSE_Sign1 was produced "
                       "and status retains the pre-signature value. No signature was "
                       "fabricated."),
            "remedy": "pip install cryptography, then re-run --sign",
        }
        out = {"ai_content_disclosure": disclosure}
        new_text = FM_DELIM + "\n" + _FrontMatter.dump(out) + "\n" + FM_DELIM + "\n" + body
        _atomic_write(report_path, new_text)
        print(json.dumps({
            "status": "ok", "signed": False, "degraded": True,
            "reason_code": "CRYPTOGRAPHY_UNAVAILABLE",
            "disclosure_status": STATUS_UNSIGNED,
            "path": str(report_path), "content_sha256": content_sha256,
            "covered_bytes": covered_bytes,
        }, ensure_ascii=False))
        return 0

    priv, pub_raw, created = load_or_create_key(crypto, args.key_file)
    kid = kid_for(pub_raw)
    payload_map = build_payload_map(content_sha256, generated_at, claim_generator)
    cose = cose_sign1(priv, payload_map, kid)

    disclosure["status"] = STATUS_SIGNED
    disclosure["signature"] = {
        "alg": COSE_ALG_LABEL,
        "cose_alg_id": COSE_ALG_ED25519,
        "cose_alg_note": ("fully-specified Ed25519 per RFC 9864; the multi-purpose "
                          "EdDSA(-8) code point is Deprecated in the IANA COSE registry"),
        "format": "COSE_Sign1 (RFC 9052), CBOR tag 18, deterministic CBOR (RFC 8949 4.2.1)",
        "kid": kid,
        "public_key_b64url": b64u(pub_raw),
        "cose_sign1_b64url": b64u(cose),
        "trust_anchor": "none — self-attested; not a C2PA trust-list credential",
        "signed_byte_range": {
            "scope": SIGNED_SCOPE,
            "start_rule": ("first byte after the newline that terminates the closing "
                           "'---' line of this front matter"),
            "end_rule": "last byte of the file",
            "covered_bytes": covered_bytes,
            "covered_sha256": content_sha256,
            "why_scoped": ("this front matter is itself part of the file; digesting the "
                           "whole file would be self-referential and could never verify"),
        },
    }
    out = {"ai_content_disclosure": disclosure}
    new_text = FM_DELIM + "\n" + _FrontMatter.dump(out) + "\n" + FM_DELIM + "\n" + body
    _atomic_write(report_path, new_text)
    print(json.dumps({
        "status": "ok", "signed": True, "degraded": False,
        "disclosure_status": STATUS_SIGNED,
        "path": str(report_path), "kid": kid,
        "key_created": created, "key_file": str(Path(args.key_file).expanduser()),
        "content_sha256": content_sha256, "covered_bytes": covered_bytes,
        "cose_alg_id": COSE_ALG_ED25519,
    }, ensure_ascii=False))
    return 0


def do_verify(args) -> int:
    report_path = Path(args.report_file)
    if not report_path.is_file():
        print(json.dumps({"status": "error", "reason": "REPORT_NOT_FOUND",
                          "path": str(report_path)}, ensure_ascii=False))
        return 2

    text = _read_report(report_path)
    fm_text, body, _off = _FrontMatter.split(text)
    if fm_text is None:
        print(json.dumps({"status": "fail", "verified": False,
                          "reason": "NO_FRONT_MATTER"}, ensure_ascii=False))
        return 1

    fm = _FrontMatter.parse(fm_text)
    disclosure = fm.get("ai_content_disclosure")
    if not isinstance(disclosure, dict):
        print(json.dumps({"status": "fail", "verified": False,
                          "reason": "NO_DISCLOSURE_BLOCK"}, ensure_ascii=False))
        return 1

    sig_block = disclosure.get("signature")
    if not isinstance(sig_block, dict):
        print(json.dumps({
            "status": "fail", "verified": False, "reason": "UNSIGNED_REPORT",
            "disclosure_status": disclosure.get("status"),
            "detail": "report carries a metadata-only disclosure with no COSE_Sign1",
        }, ensure_ascii=False))
        return 1

    crypto, reason = _load_crypto()
    if crypto is None:
        print(json.dumps({"status": "error", "verified": False,
                          "reason_code": "CRYPTOGRAPHY_UNAVAILABLE",
                          "reason": reason}, ensure_ascii=False))
        return 3

    try:
        pub_raw = b64u_decode(str(sig_block["public_key_b64url"]))
        cose_bytes = b64u_decode(str(sig_block["cose_sign1_b64url"]))
    except Exception as exc:
        print(json.dumps({"status": "fail", "verified": False,
                          "reason": "SIGNATURE_FIELDS_MALFORMED",
                          "detail": str(exc)}, ensure_ascii=False))
        return 1

    ok, payload_map, why = cose_verify(crypto, pub_raw, cose_bytes)
    if not ok:
        print(json.dumps({"status": "fail", "verified": False, "reason": why},
                         ensure_ascii=False))
        return 1

    # Recompute the covered digest from the bytes actually on disk.
    actual_sha, actual_len = _body_digest(body)
    signed_sha = payload_map.get("content_sha256")
    if actual_sha != signed_sha:
        print(json.dumps({
            "status": "fail", "verified": False, "reason": "CONTENT_DIGEST_MISMATCH",
            "detail": "report body was modified after signing",
            "signed_sha256": signed_sha, "actual_sha256": actual_sha,
            "signed_scope": payload_map.get("signed_scope"),
        }, ensure_ascii=False))
        return 1

    declared = sig_block.get("signed_byte_range", {})
    declared_sha = declared.get("covered_sha256") if isinstance(declared, dict) else None
    if declared_sha is not None and declared_sha != actual_sha:
        print(json.dumps({
            "status": "fail", "verified": False,
            "reason": "FRONT_MATTER_RANGE_DIGEST_MISMATCH",
            "declared_sha256": declared_sha, "actual_sha256": actual_sha,
        }, ensure_ascii=False))
        return 1

    if payload_map.get("status") != STATUS_SIGNED:
        print(json.dumps({
            "status": "fail", "verified": False, "reason": "STATUS_MISMATCH",
            "signed_status": payload_map.get("status"), "expected": STATUS_SIGNED,
        }, ensure_ascii=False))
        return 1

    print(json.dumps({
        "status": "ok", "verified": True,
        "kid": sig_block.get("kid"),
        "cose_alg_id": COSE_ALG_ED25519, "alg": COSE_ALG_LABEL,
        "signed_scope": payload_map.get("signed_scope"),
        "covered_bytes": actual_len, "content_sha256": actual_sha,
        "claim_generator": payload_map.get("claim_generator"),
        "c2pa_assertion": payload_map.get("c2pa_assertion"),
        "c2pa_action": payload_map.get("c2pa_action"),
        "digitalSourceType": payload_map.get("digitalSourceType"),
        "disclosure_status": payload_map.get("status"),
        "trust_note": ("self-attested signature; verifies integrity and key continuity "
                       "only, NOT third-party C2PA conformance"),
    }, ensure_ascii=False))
    return 0


def do_show_key(args) -> int:
    crypto, reason = _load_crypto()
    if crypto is None:
        print(json.dumps({"status": "error", "reason_code": "CRYPTOGRAPHY_UNAVAILABLE",
                          "reason": reason}, ensure_ascii=False))
        return 3
    priv, pub_raw, created = load_or_create_key(crypto, args.key_file)
    print(json.dumps({
        "status": "ok", "key_file": str(Path(args.key_file).expanduser()),
        "key_created_now": created, "kid": kid_for(pub_raw),
        "public_key_b64url": b64u(pub_raw), "alg": COSE_ALG_LABEL,
        "cose_alg_id": COSE_ALG_ED25519,
        "note": "private key is stored outside the package and must never be committed",
    }, ensure_ascii=False))
    return 0


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        prog="sign_disclosure.py",
        description=("COSE_Sign1 (RFC 9052) + Ed25519 self-attested AI-content "
                     "disclosure for exported stock reports. Single third-party "
                     "dependency: cryptography (Ed25519 only)."),
    )
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--sign", action="store_true",
                      help="sign REPORT and rewrite its front matter")
    mode.add_argument("--verify", action="store_true",
                      help="read REPORT back and verify its COSE_Sign1")
    mode.add_argument("--show-key", action="store_true",
                      help="print the public key / kid (creates the key on first use)")
    p.add_argument("--report-file", help="path to the exported Markdown report")
    p.add_argument("--key-file", default=str(DEFAULT_KEY_PATH),
                   help="Ed25519 private key path (default: ~/.soulbot/stock_signing_ed25519.key)")
    p.add_argument("--claim-generator", default=CLAIM_GENERATOR,
                   help="claim_generator string (must track the package version)")
    p.add_argument("--generated-at", default=None,
                   help="override the ISO-8601 timestamp (testing/determinism)")
    args = p.parse_args(argv)

    if args.show_key:
        return do_show_key(args)
    if not args.report_file:
        p.error("--report-file is required for --sign / --verify")
    if args.sign:
        return do_sign(args)
    return do_verify(args)


if __name__ == "__main__":
    sys.exit(main())
