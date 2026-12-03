"""Durable token accounting; separate transactions never commit business changes."""
import json
from datetime import datetime, timezone
from uuid import UUID, uuid4
from contextlib import contextmanager
from contextvars import ContextVar
from flask import has_request_context, has_app_context
from flask_jwt_extended import get_jwt, get_jwt_identity
from sqlalchemy import cast, func, select
from sqlalchemy.dialects.postgresql import JSONB
from app.core.calendario import ZONA_HORARIA_LIMA
from app.core.extensions import db

_principal = ContextVar('ia_quota_principal', default=None)


def principal():
    inherited = _principal.get()
    if inherited is not None:
        return inherited
    if has_request_context():
        try:
            claims = get_jwt()
            if get_jwt_identity():
                return {'usuario': int(get_jwt_identity()), 'perfil': int(claims['id_perfil']), 'local': int(claims['id_local'])}
        except RuntimeError:
            pass
    return None


@contextmanager
def accounting_scope(scope):
    token = _principal.set(scope)
    try:
        yield
    finally:
        _principal.reset(token)


def periods(now=None):
    day = (now or datetime.now(timezone.utc)).astimezone(ZONA_HORARIA_LIMA).date()
    return day, day.replace(day=1)


def validate_limit(value):
    if value is not None and (type(value) is not int or not 0 <= value <= 10**12):
        raise ValueError('El límite debe ser un entero entre 0 y 1 billón, o vacío para sin límite.')
    return value


def exceeds(limit, used, amount):
    return limit is not None and used + amount > limit


def reservation_size(body):
    payload = json.loads(body)
    output = payload.get('max_output_tokens', 0)
    if type(output) is not int or output <= 0:
        raise ValueError('La llamada necesita un máximo de tokens de salida.')
    return len(body) + output


def lock(connection):
    connection.execute(select(func.public.ia_cuota_bloquear()))


def ready(connection):
    return connection.execute(select(func.to_regprocedure("public.ia_cuota_configuracion()"))).scalar() is not None


def is_enabled():
    with db.engine.connect() as connection:
        return bool(connection.scalar(select(func.public.ia_cuota_configuracion()))['consultas_habilitadas'])


def ensure_enabled():
    from .provider import AssistantError
    if not has_app_context():
        return
    with db.engine.connect() as connection:
        if not ready(connection):
            raise AssistantError('Falta aplicar la migración de límites de IA.', 503)
        enabled = connection.scalar(select(func.public.ia_cuota_configuracion()))['consultas_habilitadas']
        if not enabled:
            raise AssistantError('El asistente está desactivado por el administrador.', 503)


def set_enabled(enabled, administrator):
    from .provider import AssistantError
    if type(enabled) is not bool:
        raise AssistantError('Selecciona un estado válido para el asistente.', 400)
    with db.engine.begin() as connection:
        lock(connection)
        old = connection.scalar(select(func.public.ia_cuota_configuracion()))['consultas_habilitadas']
        connection.execute(select(func.public.ia_cuota_habilitar(enabled, administrator)))
        auditar(connection, administrator, None, {'consultas_habilitadas': old}, {'consultas_habilitadas': enabled})


def auditar(connection, administrator, user, anterior, nuevo):
    connection.execute(select(func.public.ia_cuota_auditar(
        administrator, user, cast(anterior, JSONB), cast(nuevo, JSONB),
    )))


def reserve(body):
    from .provider import AssistantError
    scope = principal()
    if scope is None and not has_app_context():
        return None
    if scope is None:
        raise AssistantError('La llamada de IA necesita un usuario responsable del consumo.', 503)
    user = scope['usuario']
    payload = json.loads(body)
    amount = reservation_size(body)
    day, month = periods()
    with db.engine.begin() as connection:
        if not ready(connection):
            raise AssistantError('Falta aplicar la migración de límites de IA. Contacta al administrador.', 503)
        lock(connection)
        config = connection.scalar(select(func.public.ia_cuota_configuracion()))
        if not config['consultas_habilitadas']:
            raise AssistantError('El asistente está desactivado por el administrador.', 503)
        custom = connection.scalar(select(func.public.ia_cuota_personal(user)))
        limits = custom or config
        usage = connection.scalar(select(func.public.ia_cuota_consumo(user, day, month)))
        if config['activo']:
            # Byte bound is valid for textual BPE input. Media need a separate counter.
            if any(marker in body for marker in (b'input_image', b'input_file', b'input_audio')):
                raise AssistantError('Con cuotas activas, utiliza texto; los adjuntos requieren un contador multimedia.', 400)
            capped = any(value is not None for value in (limits['diario'], limits['mensual'], config['global_diario'], config['global_mensual']))
            if capped and any(tool.get('type') != 'function' for tool in payload.get('tools', [])):
                raise AssistantError('La búsqueda web y otras herramientas externas necesitan un presupuesto independiente: pueden añadir tokens que no están en la solicitud. Esta llamada no se envió.', 429)
            for limit, used, label in ((limits['diario'], usage['ud'], 'diario del usuario'),
                    (limits['mensual'], usage['um'], 'mensual del usuario'),
                    (config['global_diario'], usage['gd'], 'diario general'),
                    (config['global_mensual'], usage['gm'], 'mensual general')):
                if exceeds(limit, used, amount):
                    raise AssistantError(f'No hay saldo suficiente en el límite {label} para reservar esta llamada. Contacta al administrador.', 429)
        identity = uuid4()
        connection.execute(select(func.public.ia_cuota_reservar(
            identity, user, scope['perfil'], scope['local'], day, month,
            str(payload.get('model', ''))[:150], amount,
        )))
        return str(identity)


def settle(identity, data=None, released=False):
    if identity is None:
        return
    usage = (data or {}).get('usage') or {}
    incoming, outgoing = usage.get('input_tokens'), usage.get('output_tokens')
    confirmed = all(type(v) is int and v >= 0 for v in (incoming, outgoing))
    state = 'LIBERADO' if released else 'CONFIRMADO' if confirmed else 'INCIERTO'
    with db.engine.begin() as connection:
        total = 0 if released else incoming + outgoing if confirmed else None
        connection.execute(select(func.public.ia_cuota_liquidar(
            UUID(str(identity)), state, incoming if confirmed else None, outgoing if confirmed else None, total,
        )))


def report():
    from .provider import AssistantError
    day, month = periods()
    with db.engine.connect() as connection:
        if not ready(connection):
            raise AssistantError('Falta aplicar 20261124_ai_quotas.sql.', 503)
        valores = connection.scalar(select(func.public.ia_cuota_configuracion()))
        campos = ('activo', 'diario', 'mensual', 'global_diario', 'global_mensual', 'consultas_habilitadas')
        config = {campo: valores[campo] for campo in campos}
        rows = connection.scalar(select(func.public.ia_cuota_usuarios(day, month)))
        roles = connection.scalar(select(func.public.ia_cuota_roles()))
        locations = connection.scalar(select(func.public.ia_cuota_locales()))
        role_assignments = connection.scalar(select(func.public.ia_cuota_asignaciones_rol()))
        local_assignments = connection.scalar(select(func.public.ia_cuota_asignaciones_local()))
        perfiles_globales = {rol['id'] for rol in roles
                            if connection.scalar(select(func.public.perfil_tiene_capacidad(rol['id'], 'administrar_globalmente')))}
        by_role, by_local = {}, {}
        for assigned in role_assignments:
            by_role.setdefault(assigned['id_usuario'], []).append({'id': assigned['id'], 'nombre': assigned['nombre']})
        for assigned in local_assignments:
            by_local.setdefault(assigned['id_usuario'], []).append({'id': assigned['id'], 'nombre': assigned['nombre']})
        # PostgreSQL SUM(bigint) is numeric/Decimal; Flask would serialize it as text.
        for row in rows:
            row['roles'] = by_role.get(row['id_usuario'], [])
            row['locales'] = locations if any(role['id'] in perfiles_globales for role in row['roles']) else by_local.get(row['id_usuario'], [])
            for field in ('consumo_diario', 'consumo_mensual', 'pendiente'):
                row[field] = int(row[field])
        return {'configuracion': config, 'usuarios': rows, 'roles': roles, 'locales': locations, 'dia': day.isoformat(), 'mes': month.isoformat()}


def save(data, administrator, user=None):
    from .provider import AssistantError
    fields = ('diario', 'mensual') if user else ('diario', 'mensual', 'global_diario', 'global_mensual')
    try:
        values = {key: validate_limit(data[key]) for key in fields}
        if not user:
            if type(data['activo']) is not bool:
                raise ValueError('Activo debe ser verdadero o falso.')
            values['activo'] = data['activo']
    except (KeyError, ValueError) as error:
        raise AssistantError(str(error), 400) from None
    with db.engine.begin() as connection:
        if not ready(connection):
            raise AssistantError('Falta aplicar la migración de límites.', 503)
        lock(connection)
        if user:
            if not connection.scalar(select(func.public.ia_cuota_usuario_existe(user))):
                raise AssistantError('Usuario no encontrado.', 404)
            previous = connection.scalar(select(func.public.ia_cuota_personal(user)))
            connection.execute(select(func.public.ia_cuota_guardar_personal(
                user, values['diario'], values['mensual'], administrator,
            )))
        else:
            previous = connection.scalar(select(func.public.ia_cuota_configuracion()))
            connection.execute(select(func.public.ia_cuota_guardar_global(
                values['diario'], values['mensual'], values['global_diario'], values['global_mensual'],
                values['activo'], administrator,
            )))
        auditar(connection, administrator, user, {k: previous[k] for k in values} if previous else {}, values)


def inherit(user, administrator):
    from .provider import AssistantError
    with db.engine.begin() as connection:
        if not ready(connection):
            raise AssistantError('Falta aplicar la migración de límites.', 503)
        lock(connection)
        old = connection.scalar(select(func.public.ia_cuota_heredar(user)))
        if old:
            auditar(connection, administrator, user, old, {})
