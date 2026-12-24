"""The secret that signs the designer studio's session cookie (DESIGNER-3D-FINISH S2).

Derived from the master ``jwt_secret`` with its own label, the way ``auth._key`` is, so nobody sets, stores or
rotates a second secret. ``scripts/blue_green_deploy.sh`` runs this module in the new backend container and hands
the value to the studio container; it is printed to that pipe only.
"""
from __future__ import annotations

import hashlib
import hmac

from app.config import settings

LABEL = "planner3d-studio-session"


def derive() -> str:
    return hmac.new(settings.jwt_secret.encode(), LABEL.encode(), hashlib.sha256).hexdigest()


def main() -> None:
    print(derive())


if __name__ == "__main__":
    main()
