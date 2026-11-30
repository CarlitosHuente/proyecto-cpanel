"""
Duración de sesión según rol.

La app expira la sesión tras 45 min sin uso (app.permanent_session_lifetime). Los repartidores
(rol `despacho`) usan la web en el celular durante toda la ruta, con pausas largas entre
entregas; para no pedirles la clave a cada rato su sesión dura 12 h sin uso.

Funciona igual que la sesión estándar de Flask (cookie firmada): solo cambia el tiempo máximo
aceptado para la cookie, según el rol guardado en ella. Para todos los demás roles nada cambia.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

from flask.sessions import SecureCookieSessionInterface
from itsdangerous import BadSignature

ROLES_SESION_LARGA = {"despacho"}


def _horas_sesion_larga() -> float:
    try:
        return float(os.environ.get("SESION_DESPACHO_HORAS") or 12)
    except ValueError:
        return 12.0


class SesionPorRol(SecureCookieSessionInterface):
    def _larga(self) -> timedelta:
        return timedelta(hours=_horas_sesion_larga())

    def open_session(self, app, request):
        s = self.get_signing_serializer(app)
        if s is None:
            return None
        val = request.cookies.get(self.get_cookie_name(app))
        if not val:
            return self.session_class()
        corta = app.permanent_session_lifetime
        maximo = max(corta, self._larga())
        try:
            data, firmado = s.loads(val, max_age=int(maximo.total_seconds()), return_timestamp=True)
        except BadSignature:
            return self.session_class()
        if (data or {}).get("rol") not in ROLES_SESION_LARGA:
            if firmado.tzinfo is None:
                firmado = firmado.replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) - firmado > corta:
                return self.session_class()
        return self.session_class(data)

    def get_expiration_time(self, app, session):
        if session.permanent and session.get("rol") in ROLES_SESION_LARGA:
            return datetime.now(timezone.utc) + self._larga()
        return super().get_expiration_time(app, session)
