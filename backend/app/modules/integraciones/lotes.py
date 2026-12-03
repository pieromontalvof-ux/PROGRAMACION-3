import re

from flask import current_app
from werkzeug.exceptions import BadRequest, Conflict, NotFound

from app.modules.clientes.documentos import inferir_persona
from app.modules.clientes.service import validar

from . import repository


def validar_cliente(datos, *, exige_clasificacion=False):
    cliente = validar(datos)
    if not cliente['numero_documento']:
        raise BadRequest('Falta el tipo y número de documento.')
    if exige_clasificacion and not inferir_persona(cliente['tipo_documento'], cliente['numero_documento']):
        if 'tipo_persona' not in datos:
            raise BadRequest('Indica el tipo de persona para este documento.')
    if cliente['email'] and not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', cliente['email']):
        raise BadRequest('Corrige el correo o déjalo vacío.')
    telefono = cliente['telefono']
    if telefono:
        minimo = current_app.config['INTEGRACIONES_TELEFONO_MIN_DIGITOS']
        maximo = current_app.config['INTEGRACIONES_TELEFONO_MAX_DIGITOS']
        digitos = sum(c.isdigit() for c in telefono)
        if not re.fullmatch(r'\+?[0-9 ().-]+', telefono) or not minimo <= digitos <= maximo:
            raise BadRequest('Corrige el teléfono o déjalo vacío.')
    return cliente


def aplicar(consulta, local, usuario):
    trabajo = repository.bloquear_consulta(consulta, local)
    if trabajo is None:
        raise NotFound('Consulta no encontrada.')
    if trabajo != repository.ESTADO_CONSULTA_RESPONDIDA:
        raise Conflict('Espera a que termine la consulta antes de aplicar el lote.')
    filas = repository.bloquear_clientes_pendientes(consulta, local)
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
        repository.registrar_omitidos(omitidos, usuario)
    resultado = {'insertados': 0, 'actualizados': 0, 'repetidos': 0, 'omitidos': len(omitidos)}
    if lote:
        resultado.update(repository.combinar_clientes(lote, local, usuario))
        resultado['omitidos'] += len(omitidos)
    return resultado
