import json
import re

from sqlalchemy import text
from werkzeug.exceptions import BadRequest, Conflict, NotFound

from app.core.extensions import db
from app.modules.clientes.documentos import inferir_persona
from app.modules.clientes.service import validar


def validar_cliente(datos, *, exige_clasificacion=False):
    cliente = validar(datos)
    if not cliente['numero_documento']:
        raise BadRequest('Falta el tipo y número de documento.')
    if exige_clasificacion and not inferir_persona(cliente['tipo_documento'], cliente['numero_documento']):
        if datos.get('tipo_persona') not in ('NATURAL', 'JURIDICA'):
            raise BadRequest('Indica el tipo de persona para este documento.')
    if cliente['email'] and not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', cliente['email']):
        raise BadRequest('Corrige el correo o déjalo vacío.')
    if cliente['telefono'] and (not re.fullmatch(r'\+?[0-9 ().-]+', cliente['telefono'])
                                or not 6 <= sum(c.isdigit() for c in cliente['telefono']) <= 15):
        raise BadRequest('Corrige el teléfono o déjalo vacío.')
    return cliente


def aplicar(consulta, local, usuario):
    parametros = {'consulta': consulta, 'local': local}
    trabajo = db.session.execute(text("""
        SELECT estado FROM public.integracion_consulta
        WHERE id = :consulta AND id_local = :local FOR UPDATE
    """), parametros).scalar_one_or_none()
    if trabajo is None:
        raise NotFound('Consulta no encontrada.')
    if trabajo != 'RESPONDIO':
        raise Conflict('Espera a que termine la consulta antes de aplicar el lote.')
    filas = db.session.execute(text("""
        SELECT id, origen, datos FROM public.integracion_solicitud
        WHERE consulta_id = :consulta AND id_local = :local AND tipo = 'clientes' AND estado = 'PENDIENTE'
        ORDER BY id FOR UPDATE
    """), parametros).mappings()
    lote = []
    omitidos = []
    for fila in filas:
        origen = fila['datos'].get('acadesys')
        try:
            datos = validar_cliente(fila['datos'], exige_clasificacion=bool(origen))
        except BadRequest as error:
            omitidos.append({'id': fila['id'], 'motivo': error.description})
            continue
        lote.append({'id': fila['id'], 'origen': fila['origen'],
                     'externo': origen['idCliente'] if origen else None, **datos})
    if omitidos:
        db.session.execute(text("""
            UPDATE public.integracion_solicitud s SET mensaje = e.motivo,
                eventos = coalesce(s.eventos, '[]'::jsonb) || jsonb_build_array(jsonb_build_object(
                    'usuario', CAST(:usuario AS integer), 'fecha', statement_timestamp(),
                    'accion', 'pendiente_validacion', 'estado', 'PENDIENTE', 'mensaje', e.motivo))
            FROM jsonb_to_recordset(CAST(:omitidos AS jsonb)) AS e(id text, motivo text)
            WHERE s.id = e.id AND s.mensaje IS DISTINCT FROM e.motivo
        """), {'omitidos': json.dumps(omitidos), 'usuario': usuario})
    resultado = {'insertados': 0, 'actualizados': 0, 'repetidos': 0, 'omitidos': len(omitidos)}
    if lote:
        respuesta = db.session.execute(text("""
            CALL public.integracion_merge_clientes(CAST(:lote AS jsonb), :local, :usuario, NULL)
        """), {'lote': json.dumps(lote), 'local': local, 'usuario': usuario}).scalar_one()
        resultado.update(respuesta)
        resultado['omitidos'] += len(omitidos)
    return resultado
