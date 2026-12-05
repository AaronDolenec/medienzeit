"""CI helper (Windows end-to-end test): TLS cert, laptop device, client config.

Usage: python e2e_setup.py <workdir> <package_dir>
"""
import datetime
import ipaddress
import json
import pathlib
import sys

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "server"))
from app import db  # noqa: E402

work, package = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
work.mkdir(parents=True, exist_ok=True)

key = ec.generate_private_key(ec.SECP256R1())
name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
now = datetime.datetime.now(datetime.timezone.utc)
cert = (
    x509.CertificateBuilder()
    .subject_name(name).issuer_name(name).public_key(key.public_key())
    .serial_number(x509.random_serial_number())
    .not_valid_before(now - datetime.timedelta(hours=1))
    .not_valid_after(now + datetime.timedelta(days=2))
    .add_extension(x509.SubjectAlternativeName(
        [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
    .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
    .sign(key, hashes.SHA256())
)
(work / "cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
(work / "cert.cer").write_bytes(cert.public_bytes(serialization.Encoding.DER))
(work / "key.pem").write_bytes(key.private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))

db_path = work / "e2e.db"
db.init_db(db_path)
with db.transaction(db_path) as conn:
    device_id = db.create_device(conn, "CI-Laptop", "laptop")
    token = db.new_token(conn, device_id)
(package / "config.json").write_text(json.dumps({"server_url": "https://localhost:8443", "token": token}))
(work / "device_id").write_text(device_id)
print("setup done, device", device_id)
