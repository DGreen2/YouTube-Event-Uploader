"""Export the Windows trusted root certificates to a PEM file (for pip on SSL-inspecting networks).
Usage: python make_ca_bundle.py <output.pem>
"""
import ssl
import sys

out = sys.argv[1]
count = 0
with open(out, "w") as f:
    for store in ("ROOT", "CA"):
        for cert, encoding, _trust in ssl.enum_certificates(store):
            if encoding == "x509_asn":
                f.write(ssl.DER_cert_to_PEM_cert(cert))
                count += 1
print(f"wrote {count} certificates to {out}")
