from uuid import UUID, uuid4
from sqlalchemy import cast, func, select
from sqlalchemy.dialects.postgresql import JSONB
from flask_jwt_extended import get_jwt, get_jwt_identity
from app.core.extensions import db
from . import tools
from .provider import AssistantError


def ready():
    return bool(db.session.execute(select(func.to_regprocedure("public.ia_borrador_bloquear(uuid,integer,integer,integer)"))).scalar())


def scope():
    claims = get_jwt()
    return {'usuario': int(get_jwt_identity()), 'perfil': int(claims['id_perfil']), 'local': int(claims['id_local'])}


def require_storage():
    if not ready():
        raise AssistantError('Falta aplicar las migraciones de borradores de IA para confirmar cambios. Las consultas y el dictado sí están disponibles.', 503)


def save(plan):
    require_storage()
    identity = uuid4()
    contexto = scope()
    db.session.execute(select(func.public.ia_borrador_guardar(
        identity, contexto['usuario'], contexto['perfil'], contexto['local'], cast(plan, JSONB),
    )))
    db.session.commit()
    return str(identity)


def load(identity):
    require_storage()
    contexto = scope()
    try:
        clave = UUID(str(identity))
    except ValueError:
        raise AssistantError('Identificador de borrador invalido.', 404) from None
    filas = func.public.ia_borrador_bloquear(
        clave, contexto['usuario'], contexto['perfil'], contexto['local'],
    ).table_valued('id', 'id_usuario', 'id_perfil', 'id_local', 'plan',
                   'estado', 'resultado', 'creado_en', 'vence_en', 'vigente')
    row = db.session.execute(select(filas)).mappings().first()
    if row is None:
        raise AssistantError('El borrador no pertenece a esta sesión o ya no existe.', 404)
    return row


def marcar_estado(identity, estado, resultado=None):
    db.session.execute(select(func.public.ia_borrador_cambiar_estado(
        UUID(str(identity)), estado, cast(resultado, JSONB) if resultado is not None else None,
    )))


def cancel(identity):
    row = load(identity)
    if row['estado'] == 'PENDIENTE':
        marcar_estado(identity, 'CANCELADO')
    db.session.commit()


def perform(session, identity):
    row = load(identity)
    tools.authorize(session, row['plan']['recurso'], row['plan']['accion'])
    if row['estado'] == 'REALIZADO':
        db.session.rollback()
        return row['resultado']
    if row['estado'] != 'PENDIENTE':
        raise AssistantError('Este borrador ya fue procesado o cancelado. Actualiza el módulo antes de preparar otro.', 409)
    if not row['vigente']:
        raise AssistantError('El borrador venció. Prepara uno nuevo para revisar datos actuales.', 409)
    plan = row['plan']
    if plan['accion'] == 'editar' and tools.current_record(session, plan['recurso'], plan['id']) != plan['anterior']:
        raise AssistantError('El registro cambió después de preparar el borrador. Vuelve a prepararlo.', 409)
    # Durable claim BEFORE the existing service commits. Crash/unknown outcomes
    # remain EJECUTANDO, never automatically replayed (prevents duplicate creates).
    marcar_estado(identity, 'EJECUTANDO')
    db.session.commit()
    try:
        result = tools.execute(session, plan)
    except AssistantError as error:
        db.session.rollback()
        if error.status >= 500:
            raise AssistantError('No se pudo confirmar el resultado. Revisa el módulo antes de preparar otro cambio; este envío no se repetirá automáticamente.', 503) from None
        marcar_estado(identity, 'FALLIDO', {'mensaje': str(error)})
        db.session.commit()
        raise
    marcar_estado(identity, 'REALIZADO', result)
    db.session.commit()
    return result
