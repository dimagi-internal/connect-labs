"""Make a new canopy signing key: ``manage.py canopy_signing_key --out PATH``.

An RSA-4096 private key (it signs PS256, what the crypto policy asks for), written to
``PATH`` (mode 0600) as PKCS#8 PEM. Its public half and ``kid`` (the RFC 7638 thumbprint
canopy selects it by) go to stdout; the private key never does. Put the file into the
``CANOPY_SIGNING_KEY`` secret and delete it. The order of a rotation is
``docs/canopy-agent-panel.md`` § Rotating the signing key.
"""

import os

from canopy_sdk.keys import generate_private_key, private_pem, public_jwk, public_pem
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Write a new RSA-4096 canopy signing key to --out; print its public half and kid."

    def add_arguments(self, parser):
        parser.add_argument("--out", required=True, help="where to write the private key PEM")

    def handle(self, *args, out, **options):
        if os.path.exists(out):
            raise CommandError(f"{out} exists; refusing to overwrite a key")
        key = generate_private_key("PS256")
        fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(private_pem(key))
        self.stdout.write(public_pem(key), ending="")
        self.stdout.write(f"kid: {public_jwk(key)['kid']}  alg: PS256  (private key: {out})")
