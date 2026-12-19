"""Entrar con huella o rostro (WebAuthn), con un dispositivo simulado."""
from __future__ import annotations

import hashlib
import json
import os

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url

from renthome.web.models import AuditLog, Passkey, User

from .conftest import PASSWORD, add_user, csrf, db_session, login

ORIGIN = "http://testserver"
USER_VERIFIED, USER_PRESENT_ONLY = 0x05, 0x01


class Device:
    """Un móvil de mentira: guarda una clave privada y firma los retos como lo haría el lector de huella."""

    def __init__(self, origin: str = ORIGIN, rp_id: str = "testserver"):
        self.origin, self.rp_id = origin, rp_id
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.id = os.urandom(32)
        self.count = 0

    def _client_data(self, kind: str, challenge: str) -> bytes:
        return json.dumps({"type": kind, "challenge": challenge, "origin": self.origin}).encode()

    def _auth_data(self, flags: int, attested: bytes = b"") -> bytes:
        self.count += 1
        return hashlib.sha256(self.rp_id.encode()).digest() + bytes([flags]) + self.count.to_bytes(4, "big") + attested

    def create(self, options: dict) -> dict:
        numbers = self.key.public_key().public_numbers()
        cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: numbers.x.to_bytes(32, "big"), -3: numbers.y.to_bytes(32, "big")})
        attested = bytes(16) + len(self.id).to_bytes(2, "big") + self.id + cose
        attestation = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": self._auth_data(0x45, attested)})
        return {"id": bytes_to_base64url(self.id), "rawId": bytes_to_base64url(self.id), "type": "public-key",
                "response": {"clientDataJSON": bytes_to_base64url(self._client_data("webauthn.create", options["challenge"])),
                             "attestationObject": bytes_to_base64url(attestation)}}

    def get(self, options: dict, flags: int = USER_VERIFIED) -> dict:
        client_data = self._client_data("webauthn.get", options["challenge"])
        auth_data = self._auth_data(flags)
        signature = self.key.sign(auth_data + hashlib.sha256(client_data).digest(), ec.ECDSA(hashes.SHA256()))
        return {"id": bytes_to_base64url(self.id), "rawId": bytes_to_base64url(self.id), "type": "public-key",
                "response": {"clientDataJSON": bytes_to_base64url(client_data),
                             "authenticatorData": bytes_to_base64url(auth_data),
                             "signature": bytes_to_base64url(signature), "userHandle": None}}


def header(client: TestClient, path: str) -> dict:
    return {"X-CSRF-Token": csrf(client, path)}


def activate(app, email: str, device: Device) -> TestClient:
    client = login(app, email)
    headers = header(client, "/cuenta")
    options = client.post("/cuenta/biometria/opciones", json={"password": PASSWORD}, headers=headers)
    assert options.status_code == 200
    saved = client.post("/cuenta/biometria", json=device.create(options.json()), headers=headers)
    assert saved.status_code == 200 and saved.json() == {"redirect": "/cuenta"}
    return client


def enter(app, device: Device, **kwargs):
    client = TestClient(app)
    headers = header(client, "/login")
    options = client.post("/login/biometria/opciones", headers=headers).json()
    return client, client.post("/login/biometria", json=device.get(options, **kwargs), headers=headers)


def test_activation_asks_for_the_device_reader_and_stores_only_the_public_key(app):
    uid = add_user(app, "a@example.org")
    client = login(app, "a@example.org")
    headers = header(client, "/cuenta")
    options = client.post("/cuenta/biometria/opciones", json={"password": PASSWORD}, headers=headers).json()
    selection = options["authenticatorSelection"]
    assert selection == {"authenticatorAttachment": "platform", "residentKey": "required",
                         "requireResidentKey": True, "userVerification": "required"}
    assert options["rp"]["id"] == "testserver" and base64url_to_bytes(options["user"]["id"]) == str(uid).encode()

    device = Device()
    client.post("/cuenta/biometria", json=device.create(options), headers=headers)
    with db_session(app) as db:
        passkey = db.query(Passkey).one()
        assert passkey.user_id == uid and passkey.credential_id == device.id and passkey.label == "Dispositivo"
        assert db.query(AuditLog).filter_by(action="biometria_activada").count() == 1
    page = client.get("/cuenta").text
    assert "puedes entrar en este dispositivo" in page and "Quitar" in page


def test_activation_needs_password_session_and_csrf(app):
    add_user(app, "a@example.org")
    client = login(app, "a@example.org")
    headers = header(client, "/cuenta")
    assert client.post("/cuenta/biometria/opciones", json={"password": "otra"}, headers=headers).status_code == 403
    assert client.post("/cuenta/biometria/opciones", json={"password": PASSWORD}).status_code == 403   # sin token
    anonymous = TestClient(app)
    assert anonymous.post("/cuenta/biometria/opciones", json={"password": PASSWORD},
                          headers=header(anonymous, "/login")).status_code == 401
    # sin haber pedido antes las opciones no hay reto que firmar
    assert client.post("/cuenta/biometria", json=Device().create({"challenge": "AAAA"}), headers=headers).status_code == 400
    with db_session(app) as db:
        assert db.query(Passkey).count() == 0


def test_login_with_the_device_opens_a_session(app):
    uid = add_user(app, "a@example.org")
    device = Device()
    activate(app, "a@example.org", device)

    client, response = enter(app, device)
    assert response.status_code == 200 and response.json() == {"redirect": "/"}
    assert client.get("/cuenta", follow_redirects=False).status_code == 200
    with db_session(app) as db:
        assert db.query(Passkey).one().last_used_at is not None and db.get(User, uid).last_login_at is not None
        assert db.query(AuditLog).filter(AuditLog.detail.like("huella%")).count() == 1


def test_login_rejects_forgeries(app):
    add_user(app, "a@example.org")
    device = Device()
    activate(app, "a@example.org", device)

    stranger = Device()
    assert enter(app, stranger)[1].status_code == 401                          # dispositivo no activado
    impostor = Device()
    impostor.id = device.id
    assert enter(app, impostor)[1].status_code == 401                          # mismo identificador, otra clave
    phishing = Device(origin="https://renthome.example")
    phishing.id, phishing.key = device.id, device.key
    assert enter(app, phishing)[1].status_code == 401                          # firmado para otra web
    client, unverified = enter(app, device, flags=USER_PRESENT_ONLY)
    assert unverified.status_code == 401                                       # sin comprobar huella ni rostro
    assert client.get("/cuenta", follow_redirects=False).status_code == 303


def test_a_challenge_cannot_be_reused(app):
    add_user(app, "a@example.org")
    device = Device()
    activate(app, "a@example.org", device)
    client = TestClient(app)
    headers = header(client, "/login")
    options = client.post("/login/biometria/opciones", headers=headers).json()
    answer = device.get(options)
    assert client.post("/login/biometria", json=answer, headers=headers).status_code == 200
    replay = TestClient(app)
    assert replay.post("/login/biometria", json=answer, headers=header(replay, "/login")).status_code == 401


def test_login_fails_for_deactivated_account_and_blocks_after_repeated_failures(app):
    uid = add_user(app, "a@example.org")
    device = Device()
    activate(app, "a@example.org", device)
    with db_session(app) as db:
        db.get(User, uid).is_active = False
        db.commit()
    for _ in range(5):
        assert enter(app, device)[1].status_code == 401
    blocked = TestClient(app)
    assert blocked.post("/login/biometria/opciones", headers=header(blocked, "/login")).status_code == 429


def test_removing_a_device_only_works_for_its_owner(app):
    add_user(app, "a@example.org")
    add_user(app, "b@example.org")
    device = Device()
    owner = activate(app, "a@example.org", device)
    with db_session(app) as db:
        passkey_id = db.query(Passkey).one().id

    other = login(app, "b@example.org")
    assert other.post(f"/cuenta/biometria/{passkey_id}/eliminar", data={"csrf_token": csrf(other, "/cuenta")},
                      follow_redirects=False).status_code == 404
    removed = owner.post(f"/cuenta/biometria/{passkey_id}/eliminar", data={"csrf_token": csrf(owner, "/cuenta")},
                         follow_redirects=False)
    assert removed.status_code == 303
    assert enter(app, device)[1].status_code == 401
    with db_session(app) as db:
        assert db.query(Passkey).count() == 0


def test_passkeys_leave_with_the_account_and_appear_in_the_export(app):
    uid = add_user(app, "a@example.org")
    client = activate(app, "a@example.org", Device())
    export = client.post("/mis-datos/exportar", data={"csrf_token": csrf(client, "/mis-datos")})
    assert b"accesos_con_huella_o_rostro" in export.content and b"public_key" not in export.content
    with db_session(app) as db:
        db.delete(db.get(User, uid))
        db.commit()
        assert db.query(Passkey).count() == 0


def test_login_page_offers_biometrics_and_policy_allows_them(app):
    response = TestClient(app).get("/login")
    assert "data-passkey-login hidden" in response.text and "/static/js/passkeys.js" in response.text
    assert "publickey-credentials-get=(self)" in response.headers["permissions-policy"]
