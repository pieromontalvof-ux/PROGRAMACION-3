import json

from sqlalchemy import text

from app.core.extensions import db


ESTADO_PENDIENTE = 'PENDIENTE'
ESTADO_CONSULTA_RESPONDIDA = 'RESPONDIO'
TIPO_CLIENTES = 'clientes'
ACCION_PENDIENTE_VALIDACION = 'pendiente_validacion'


def bloquear_consulta(consulta, local):
    return db.session.execute(text("""
        SELECT estado FROM public.integracion_consulta
        WHERE id = :consulta AND id_local = :local FOR UPDATE
    """), {'consulta': consulta, 'local': local}).scalar_one_or_none()


def bloquear_clientes_pendientes(consulta, local):
    return db.session.execute(text("""
        SELECT id, origen, datos FROM public.integracion_solicitud
        WHERE consulta_id = :consulta AND id_local = :local AND tipo = :tipo AND estado = :estado
        ORDER BY id FOR UPDATE
    """), {
        'consulta': consulta,
        'local': local,
        'tipo': TIPO_CLIENTES,
        'estado': ESTADO_PENDIENTE,
    }).mappings()


def registrar_omitidos(omitidos, usuario):
    db.session.execute(text("""
        UPDATE public.integracion_solicitud s SET mensaje = e.motivo,
            eventos = coalesce(s.eventos, '[]'::jsonb) || jsonb_build_array(jsonb_build_object(
                'usuario', CAST(:usuario AS integer), 'fecha', statement_timestamp(),
                'accion', CAST(:accion AS text), 'estado', CAST(:estado AS text), 'mensaje', e.motivo))
        FROM jsonb_to_recordset(CAST(:omitidos AS jsonb)) AS e(id text, motivo text)
        WHERE s.id = e.id AND s.estado = :estado AND s.mensaje IS DISTINCT FROM e.motivo
    """), {
        'omitidos': json.dumps(omitidos),
        'usuario': usuario,
        'estado': ESTADO_PENDIENTE,
        'accion': ACCION_PENDIENTE_VALIDACION,
    })


def combinar_clientes(lote, local, usuario):
    return db.session.execute(text("""
        CALL public.integracion_merge_clientes(CAST(:lote AS jsonb), :local, :usuario, NULL)
    """), {'lote': json.dumps(lote), 'local': local, 'usuario': usuario}).scalar_one()
