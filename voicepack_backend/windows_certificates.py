"""Export Windows trusted-root certificates for pip --cert, refreshed whenever the set changes.

Run with ``python -m voicepack_backend.windows_certificates --app-root <root>`` from the
application root: pip ships certifi's CA list, which does not know the roots a local proxy
(Watt Toolkit, Steam++ and friends) installs into the Windows store, so HTTPS verification
fails only for pip.
"""
import argparse
import base64
import ctypes
import hashlib
import ssl
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = "voicepack_backend"

from .storage import write_text_atomic

from .storage import file_hash, read_json, utc_now, write_json

PEM_RELATIVE = Path("verification/install/windows-roots.pem")
CERT_STORE_PROV_SYSTEM_W = 10
X509_ASN_ENCODING = 0x00000001
CERT_SYSTEM_STORE_CURRENT_USER = 0x00010000
CERT_SYSTEM_STORE_LOCAL_MACHINE = 0x00020000
BEGIN = "-----BEGIN CERTIFICATE-----"
END = "-----END CERTIFICATE-----"

# Only these mean "this platform cannot hand us crypt32": a missing dll, a WinError from the
# store calls, or ctypes.WinDLL not existing at all off Windows. TypeError/ValueError are our own
# programming mistakes and are never downgraded to "fall back to ssl".
PLATFORM_UNAVAILABLE = (OSError, ImportError, AttributeError)
# Why a store was skipped and why crypt32 was abandoned; reset by every enumeration, persisted in
# the sidecar so a refusal is recorded rather than silently dropped (docs/third_party_setup.md).
_skipped_stores = []
_ignored_errors = []


def _last_error():
    """The Win32 error of the last failed crypt32 call; the library is loaded with use_last_error."""
    return ctypes.get_last_error()


class CertificateContext(ctypes.Structure):
    _fields_ = [("dwCertEncodingType", ctypes.c_uint32),
                ("pbCertEncoded", ctypes.POINTER(ctypes.c_byte)),
                ("cbCertEncoded", ctypes.c_uint32),
                ("pCertInfo", ctypes.c_void_p),
                ("hCertStore", ctypes.c_void_p)]


def fingerprint(der):
    """SHA-1 of the DER bytes; measured identical to the Thumbprint certutil reports."""
    return hashlib.sha1(der).hexdigest().upper()


def _crypt32():
    library = ctypes.WinDLL("crypt32", use_last_error=True)
    # Store handles are 64-bit pointers: without restype the default c_int truncates them.
    library.CertOpenStore.restype = ctypes.c_void_p
    library.CertOpenStore.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
                                      ctypes.c_uint32, ctypes.c_void_p]
    library.CertEnumCertificatesInStore.restype = ctypes.c_void_p
    library.CertEnumCertificatesInStore.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    library.CertCloseStore.restype = ctypes.c_uint32
    library.CertCloseStore.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    return library


def _store_certificates(library, flags, tag):
    handle = library.CertOpenStore(CERT_STORE_PROV_SYSTEM_W, X509_ASN_ENCODING, None, flags,
                                   ctypes.cast(ctypes.create_unicode_buffer("ROOT"), ctypes.c_void_p))
    if not handle:
        # The local-machine store answers error 5 (access denied) for every non-elevated run,
        # which is the normal case rather than a fault. It is still recorded, so a PEM can be
        # traced back to the scopes that were actually read.
        _skipped_stores.append({"store": tag, "error": int(_last_error() or 0)})
        return []
    found = []
    try:
        previous = ctypes.c_void_p()
        while True:
            pointer = library.CertEnumCertificatesInStore(handle, previous)
            if not pointer:
                break
            context = ctypes.cast(pointer, ctypes.POINTER(CertificateContext)).contents
            found.append((ctypes.string_at(context.pbCertEncoded, context.cbCertEncoded), tag))
            # The call frees the context handed in as its previous pointer, so nothing frees twice.
            previous = ctypes.c_void_p(pointer)
    finally:
        library.CertCloseStore(handle, 0)
    return found


def _ctypes_pairs():
    """(DER, tag) pairs from the Windows root stores; only the current-user store is guaranteed."""
    library = _crypt32()
    pairs = []
    for name, flags in (("LM", CERT_SYSTEM_STORE_LOCAL_MACHINE), ("CU", CERT_SYSTEM_STORE_CURRENT_USER)):
        pairs.extend(_store_certificates(library, flags, "ctypes:" + name))
    return pairs


def _ssl_pairs():
    """(DER, tag) pairs through Python's own store view, the fallback when crypt32 is unreachable."""
    if not hasattr(ssl, "enum_certificates"):
        return []
    return [(der, "ssl") for der, encoding, _trust in ssl.enum_certificates("ROOT")
            if encoding == "x509_asn"]


def _raw_pairs():
    """Every certificate the platform exposes, before deduplication.

    A crypt32 that cannot be reached at all falls back to ssl; a TypeError/ValueError from our
    own ctypes wiring propagates with its traceback instead of being buried as "no certificates".
    """
    try:
        pairs = _ctypes_pairs()
    except PLATFORM_UNAVAILABLE as exc:
        _ignored_errors.append("crypt32 unavailable (%s: %s); used ssl.enum_certificates instead"
                               % (type(exc).__name__, exc))
        pairs = []
    if pairs:
        return pairs
    fallback = _ssl_pairs()
    if fallback:
        _ignored_errors.append("crypt32 returned no certificate; used ssl.enum_certificates instead")
    return fallback


def _enumerate() -> list:
    """Deduplicated (DER, source tag) pairs; Windows lists one root in several stores.

    A repeated fingerprint keeps the first copy's bytes but lists both stores in its tag, so the
    sidecar can still say which scopes were read.
    """
    del _skipped_stores[:]
    del _ignored_errors[:]
    found = {}
    for der, tag in _raw_pairs():
        scopes = found.setdefault(fingerprint(der), [der, []])
        if tag not in scopes[1]:
            scopes[1].append(tag)
    return [(der, ", ".join(scopes)) for der, scopes in found.values()]


def _source_label(pairs):
    """Which root stores actually contributed, so a PEM can be traced back to its scope."""
    tags = {piece for _der, tag in pairs for piece in tag.split(", ")}
    if "ssl" in tags:
        return "ssl"
    scopes = [name for name in ("LM", "CU") if "ctypes:" + name in tags]
    return "ctypes:" + "+".join(scopes) if scopes else ", ".join(sorted(tags))


def _bundle_text(pairs):
    blocks = ["%s\n%s\n%s" % (BEGIN, base64.encodebytes(der).decode("ascii").strip(), END)
              for der, _tag in pairs]
    return "\n".join(blocks) + "\n"


def _record(path):
    try:
        value = read_json(path)
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _atomic_write(target, text):
    """Publish text as target through the storage facade (fsync + transient-handle retry).

    ``newline=""`` is load-bearing and must stay explicit: the PEM is published with \n
    line endings and the facade's default (None) would translate them to \r\n on Windows,
    silently changing the bytes that ``pem_sha256`` pins in the sidecar. A transient
    denial of the swap (WinError 5/32/33 — an antivirus handle, seen live in
    full_run8) is retried by the facade instead of failing the export.
    """
    write_text_atomic(target, text, encoding="utf-8", newline="")


def _take_diagnostics():
    """Snapshot and reset why stores were skipped or crypt32 was abandoned; never lost silently."""
    skipped, ignored = list(_skipped_stores), list(_ignored_errors)
    del _skipped_stores[:]
    del _ignored_errors[:]
    return skipped, ignored


def ensure(app_root) -> "Path | None":
    """Write or refresh the PEM bundle under app_root and return its path, None when empty.

    Enumeration runs on every call instead of short-circuiting on an existing file: a root
    installed by a proxy after the first export has to reach pip, otherwise the failure is the
    same CERTIFICATE_VERIFY_FAILED the installer already died on. Nothing is written while both
    fingerprints hold: the root set is unchanged and the bundle on disk is still the bytes this
    module published, so an unchanged set keeps its mtime and a replaced PEM gets rewritten.
    """
    target = Path(app_root) / PEM_RELATIVE
    pairs = _enumerate()
    skipped, ignored = _take_diagnostics()
    if not pairs:
        return None
    sidecar = Path(str(target) + ".json")
    unique = {fingerprint(der) for der, _tag in pairs}
    digest = hashlib.sha256("\n".join(sorted(unique)).encode("ascii")).hexdigest()
    text = _bundle_text(pairs)
    bundle_digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    record = _record(sidecar) or {}
    if (target.is_file() and record.get("fingerprint_sha256") == digest
            and record.get("pem_sha256") == file_hash(target)):
        return target
    _atomic_write(target, text)
    write_json(sidecar, {"fingerprint_sha256": digest, "pem_sha256": bundle_digest,
                         "count": len(unique), "source": _source_label(pairs),
                         "stores_skipped": skipped,
                         "fallback_errors": ignored,
                         "generated_at": utc_now()})
    return target


def main(argv=None) -> int:
    """Print the PEM path on stdout; every diagnostic goes to stderr so the path stays parseable."""
    from .application_paths import get_app_paths
    parser = argparse.ArgumentParser(description="Export the Windows trusted-root store as a PEM bundle for pip --cert")
    parser.add_argument("--app-root", type=Path, default=get_app_paths().app_root)
    arguments = parser.parse_args(argv)
    try:
        path = ensure(arguments.app_root)
    except Exception as exc:
        print("Root certificate export failed: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        print("Next step: fix the cause and re-run this module; the export is atomic, so a failure "
              "leaves the previous PEM bundle untouched and no half-written file behind. If it keeps "
              "failing, install without letting pip fall back to certifi roots.", file=sys.stderr)
        return 1
    if path is None:
        print("Root certificate export produced no certificate: both crypt32 and ssl.enum_certificates "
              "came back empty. Dropping pip --cert here would fall back to certifi and fail behind proxy "
              "roots, so the installation must stop. Next step: check that the Windows certificate store "
              "is reachable from this account (and that the process is not running with a stripped "
              "crypt32), then re-run the installer.", file=sys.stderr)
        return 3
    record = _record(Path(str(path) + ".json")) or {}
    print("Windows root certificates: %s collected from %s." % (record.get("count", "?"), record.get("source", "?")),
          file=sys.stderr)
    for entry in record.get("stores_skipped") or []:
        print("The %s root store was not read: WinError %s." % (entry.get("store", "?"), entry.get("error", "?")),
              file=sys.stderr)
    for note in record.get("fallback_errors") or []:
        print("Root certificate fallback recorded: %s" % note, file=sys.stderr)
    if record.get("source") == "ctypes:CU":
        print("The local-machine root store is not readable without administrator rights; the "
              "current-user store was used, which is where proxy roots are installed.", file=sys.stderr)
    print(str(Path(path).resolve()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
