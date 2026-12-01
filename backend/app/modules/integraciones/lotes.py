import json
import re

from sqlalchemy import text
from werkzeug.exceptions import BadRequest, Conflict, NotFound

from app.core.extensions import db
from app.modules.clientes.documentos import inferir_persona
from app.modules.clientes.service import validar


# validar_cliente recibe los datos y una opción que exige resolver la clasificación de persona
# cuando no se puede inferir automáticamente.
def validar_cliente(datos, *, exige_clasificacion=False):
    # Reutiliza validar del directorio. Obtiene valores normalizados y verifica nombre, tipo y
    # número de documento según las reglas base.
    cliente = validar(datos)
    # Comprueba que el registro tenga un número de documento informado.
    if not cliente['numero_documento']:
        # Sin ese dato, la fila queda fuera del lote. El llamador conserva el motivo en la solicitud.
        raise BadRequest('Falta el tipo y número de documento.')
    # Si la clasificación es exigida y el documento no permite inferirla, pasa a comprobar lo que
    # envió el origen o corrigió el operador.
    if exige_clasificacion and not inferir_persona(cliente['tipo_documento'], cliente['numero_documento']):
        # Exige que ese valor explícito sea NATURAL o JURIDICA.
        if datos.get('tipo_persona') not in ('NATURAL', 'JURIDICA'):
            # Si falta una opción aceptada, la fila queda pendiente por clasificación.
            raise BadRequest('Indica el tipo de persona para este documento.')
    # Si hay correo, revisa su forma con una expresión regular, un patrón que el texto debe cumplir.
    if cliente['email'] and not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', cliente['email']):
        # Si la forma es incorrecta, el mensaje indica corregir el correo o dejarlo vacío. El correo es
        # opcional.
        raise BadRequest('Corrige el correo o déjalo vacío.')
    # Si hay teléfono, acepta un + inicial opcional y permite dígitos, espacios, paréntesis, puntos
    # y guiones.
    if cliente['telefono'] and (not re.fullmatch(r'\+?[0-9 ().-]+', cliente['telefono'])
                                # Cuenta solo los dígitos del teléfono y acepta entre 6 y 15.
                                or not 6 <= sum(c.isdigit() for c in cliente['telefono']) <= 15):
        # Si alguna comprobación del teléfono falla, la fila queda pendiente y el usuario puede corregir
        # el número o vaciarlo.
        raise BadRequest('Corrige el teléfono o déjalo vacío.')
    # Devuelve el cliente normalizado. La dirección es opcional y se controla con las reglas base de
    # texto y longitud.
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
