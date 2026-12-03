from base64 import urlsafe_b64encode
from datetime import datetime, timedelta, timezone
from functools import wraps
from hmac import compare_digest, digest
from hashlib import sha256
import json
from secrets import token_urlsafe
from urllib.parse import parse_qsl, urlencode, urlsplit
from uuid import UUID, uuid4

from cryptography.fernet import Fernet, InvalidToken
from flask import Blueprint, current_app, jsonify, request
from flask_jwt_extended import get_jwt, get_jwt_identity, verify_jwt_in_request
from sqlalchemy import UniqueConstraint, case, func, insert, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from werkzeug.exceptions import BadRequest, Conflict, Forbidden, HTTPException, NotFound, ServiceUnavailable, Unauthorized

from app.core.extensions import db
from app.core.local_scope import local_actual
from app.core.profile_capabilities import perfil_tiene_capacidad
from app.modules.catalogos import repository as catalogo
from app.modules.catalogos.service import crear_proveedor_catalogo
from app.modules.clientes import service as clientes
from app.modules.clientes.documentos import inferir_persona

from . import acadesys, external, lotes

bp = Blueprint('integraciones', __name__)


class Solicitud(db.Model):
    __tablename__ = 'integracion_solicitud'
    __table_args__ = (UniqueConstraint('id_local', 'origen', 'tipo', 'clave'), {'schema': 'public'})
    id = db.Column(db.String(36), primary_key=True)
    id_local = db.Column(db.Integer, nullable=False)
    origen = db.Column(db.String(120), nullable=False)
    tipo = db.Column(db.String(15), nullable=False)
    clave = db.Column(db.String(128), nullable=False)
    datos = db.Column(db.JSON, nullable=False)
    estado = db.Column(db.String(15), nullable=False, default='PENDIENTE')
    recibido_en = db.Column(db.DateTime(timezone=True), nullable=False, server_default=func.now())
    revisado_en = db.Column(db.DateTime(timezone=True))
    revisado_por = db.Column(db.Integer)
    id_registro = db.Column(db.String(36))
    mensaje = db.Column(db.Text)
    consulta_id = db.Column(db.String(36))
    eventos = db.Column(db.JSON, nullable=False, default=list)


class ClaveIntegracion(db.Model):
    __tablename__ = 'integracion_clave'
    __table_args__ = {'schema': 'public'}
    id = db.Column(db.String(36), primary_key=True)
    id_local = db.Column(db.Integer, nullable=False)
    nombre = db.Column(db.String(80), nullable=False)
    origen = db.Column(db.String(120), nullable=False)
    permiso = db.Column(db.String(24), nullable=False)
    vence_en = db.Column(db.DateTime(timezone=True))
    revocado_en = db.Column(db.DateTime(timezone=True))
    revocado_por = db.Column(db.Integer)
    huella = db.Column(db.String(64), nullable=False, unique=True)
    creado_por = db.Column(db.Integer, nullable=False)
    creado_en = db.Column(db.DateTime(timezone=True), server_default=func.now(), nullable=False)


class ConsultaIntegracion(db.Model):
    __tablename__ = 'integracion_consulta'
    __table_args__ = {'schema': 'public'}
    id = db.Column(db.String(36), primary_key=True)
    host = db.Column(db.String(253), nullable=False)
    usuario = db.Column(db.Integer, nullable=False)
    fecha = db.Column(db.DateTime(timezone=True), nullable=False, server_default=func.now())
    codigo = db.Column(db.Integer, nullable=False)
    resumen = db.Column(db.JSON)
    url = db.Column(db.String(2048))
    tipo = db.Column(db.String(15))
    id_local = db.Column(db.Integer)
    estado = db.Column(db.String(15))
    intentos = db.Column(db.Integer, nullable=False, default=0)
    ejecutar_en = db.Column(db.DateTime(timezone=True))
    mensaje = db.Column(db.Text)
    errores = db.Column(db.JSON)
    cursor = db.Column(db.Text)
    clave_cifrada = db.Column(db.Text)


def exigir_admin():
    token = get_jwt()
    perfil = token.get('id_perfil')
    usuario = get_jwt_identity()
    if token.get('tipo_token') != 'operativo' or type(perfil) is not int:
        raise Forbidden('Selecciona un perfil de administracion.')
    if not perfil_tiene_capacidad(perfil, 'administrar_globalmente'):
        raise Forbidden('Solo administracion puede revisar solicitudes.')
    if not db.session.scalar(select(func.public.auth_usuario_tiene_perfil(int(usuario), perfil))):
        raise Forbidden('El perfil ya no esta asignado.')
    return int(usuario)


def admin(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        verify_jwt_in_request()
        return view(exigir_admin(), *args, **kwargs)
    return wrapper


def configuracion_entrada():
    config = current_app.config
    clave = config.get('INTEGRACIONES_API_TOKEN', '')
    try:
        local = int(config.get('INTEGRACIONES_API_LOCAL') or 0)
    except (ValueError, TypeError):
        local = 0
    origen = config.get('INTEGRACIONES_API_ORIGEN')
    if len(clave) < 32 or local < 1 or not origen or len(origen) > 120:
        raise ServiceUnavailable('La entrada API no esta configurada.')
    return local, origen, clave


def identidad_externa():
    esquema, _, recibida = request.headers.get('Authorization', '').partition(' ')
    if esquema.lower() != 'bearer' or not 32 <= len(recibida) <= 256:
        raise Unauthorized('Clave API invalida.')
    try:
        local, origen, clave = configuracion_entrada()
    except ServiceUnavailable:
        pass
    else:
        if compare_digest(recibida.encode(), clave.encode()):
            return local, origen, 'ambos', None
    huella = sha256(recibida.encode()).hexdigest()
    conector = db.session.scalar(select(ClaveIntegracion).filter_by(huella=huella, revocado_en=None).where(
        (ClaveIntegracion.vence_en.is_(None)) | (ClaveIntegracion.vence_en > func.now())
    ))
    if conector is None:
        raise Unauthorized('Clave API invalida.')
    return conector.id_local, conector.origen, conector.permiso, conector.id


def estado(item):
    return {'id': item.id, 'estado': item.estado, 'id_registro': item.id_registro}


CAMPOS_ACTUALIZABLES = ('nombre', 'tipo_persona', 'tipo_documento', 'numero_documento', 'email', 'telefono', 'direccion')


def candidato_cliente(item, *, bloquear=False):
    datos = clientes.validar(item.datos)
    referencia = item.datos.get('acadesys')
    por_origen = None
    if referencia:
        identidad = referencia['idCliente']
        if bloquear:
            bloqueo = f'acadesys:{item.origen}:{identidad}'
            db.session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(bloqueo, 0))))
        previo = db.session.scalar(select(Solicitud.id_registro).filter_by(
            origen=item.origen, tipo='clientes',
        ).where(Solicitud.estado.in_(('AGREGADO', 'ACTUALIZADO', 'YA_REGISTRADO')),
                Solicitud.datos['acadesys']['idCliente'].as_string() == identidad,
                Solicitud.id_registro.is_not(None)).order_by(Solicitud.revisado_en.desc()).limit(1))
        if previo:
            por_origen = clientes.obtener(item.id_local, previo)
    por_documento = clientes.por_documento(datos['tipo_documento'], datos['numero_documento']) if datos['numero_documento'] else None
    if por_origen and por_documento and por_origen['id_cliente'] != por_documento['id_cliente']:
        raise Conflict('El documento corresponde a otro cliente. Revisa la identidad antes de continuar.')
    existente = por_origen or por_documento
    if not existente:
        return 'NUEVO', None, {}, {}
    if bloquear:
        if not clientes.bloquear_integracion(existente['id_cliente']):
            raise Conflict('El cliente cambio mientras se revisaba la solicitud.')
        existente = clientes.obtener(item.id_local, existente['id_cliente'])
    nuevos = {campo: existente[campo] for campo in CAMPOS_ACTUALIZABLES}
    for campo in ('nombre', 'email', 'telefono', 'direccion'):
        if datos[campo] is not None:
            nuevos[campo] = datos[campo]
    if datos['numero_documento']:
        numero = datos['numero_documento']
        if datos['tipo_documento'] == existente['tipo_documento'] and numero.upper() == (existente['numero_documento'] or '').strip().upper():
            numero = existente['numero_documento']
        nuevos.update(tipo_documento=datos['tipo_documento'], numero_documento=numero,
                      tipo_persona=datos['tipo_persona'])
    cambios = {campo: {'anterior': existente[campo], 'nuevo': nuevos[campo]}
               for campo in CAMPOS_ACTUALIZABLES if existente[campo] != nuevos[campo]}
    return ('ACTUALIZAR' if cambios else 'YA_REGISTRADO'), existente['id_cliente'], cambios, nuevos


def identificar_revision(identidad, cambios):
    canonico = json.dumps([identidad, cambios], sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return sha256(canonico.encode()).hexdigest()


def requiere_clasificacion(item):
    return bool(item.datos.get('acadesys')) and not item.datos.get('tipo_persona') and not inferir_persona(
        item.datos.get('tipo_documento'), item.datos.get('numero_documento'),
    )


def detalle(item, *, comparar=False):
    resultado = {
        **estado(item), 'id_local': item.id_local, 'origen': item.origen, 'tipo': item.tipo,
        'datos': item.datos, 'recibido_en': item.recibido_en.isoformat(),
        'revisado_en': item.revisado_en.isoformat() if item.revisado_en else None,
        'revisado_por': item.revisado_por, 'mensaje': item.mensaje,
        'eventos': [{campo: evento[campo] for campo in ('usuario', 'fecha', 'accion', 'estado', 'mensaje', 'campos')
                     if campo in evento} for evento in item.eventos],
    }
    sin_clasificar = requiere_clasificacion(item)
    if sin_clasificar:
        resultado['datos'] = {campo: valor for campo, valor in item.datos.items() if campo != 'tipo_persona'}
    if comparar and item.tipo == 'clientes' and item.estado in ('PENDIENTE', 'ERROR'):
        try:
            modo, identidad, cambios, nuevos = candidato_cliente(item)
            if modo == 'NUEVO' and sin_clasificar:
                modo = 'CLASIFICAR'
            resultado.update(modo=modo, cambios=cambios, revision=identificar_revision(identidad, cambios))
            if identidad:
                resultado['cliente_actual'] = {
                    campo: cambios[campo]['anterior'] if campo in cambios else nuevos[campo]
                    for campo in CAMPOS_ACTUALIZABLES
                }
        except (BadRequest, Conflict) as error:
            resultado.update(modo='REVISAR', mensaje=error.description)
        if item.consulta_id:
            try:
                lotes.validar_cliente(item.datos, exige_clasificacion=bool(item.datos.get('acadesys')))
                proteger_identidad(resultado.get('cambios', {}))
            except (BadRequest, Conflict) as error:
                resultado.update(modo='REVISAR', motivo_revision=error.description)
                cambios = resultado.get('cambios', {})
                if isinstance(error, Conflict) and 'nombre' in cambios and not (
                    {'tipo_persona', 'tipo_documento', 'numero_documento'} & cambios.keys()
                ):
                    resultado['conflicto_nombre'] = True
            else:
                if resultado.get('modo') == 'REVISAR' or item.mensaje:
                    resultado['motivo_revision'] = resultado.get('mensaje')
                    if item.estado == 'PENDIENTE':
                        resultado['modo'] = 'REVISAR'
    return resultado


def proteger_identidad(cambios):
    nombre = cambios.get('nombre')
    if nombre and ' '.join(nombre['anterior'].lower().split()) != ' '.join(nombre['nuevo'].lower().split()):
        raise Conflict('El documento ya está registrado con otro nombre. Contrasta ambos datos antes de corregir la solicitud.')
    if {'tipo_persona', 'tipo_documento', 'numero_documento'} & cambios.keys():
        raise Conflict('La identidad o el tipo de persona difiere del directorio. Verifica el documento con el origen.')


def seleccionar_campos(datos, campos):
    resultado = {}
    for campo in campos:
        if campo in datos:
            valor = datos[campo]
            if valor is not None and not isinstance(valor, str):
                raise BadRequest(f'{campo} debe ser texto.')
            resultado[campo] = valor
    return resultado


def datos_visibles(tipo, datos):
    if not isinstance(datos, dict):
        raise BadRequest('Envia un registro JSON.')
    campos = ('nombre', 'tipo_persona', 'tipo_documento', 'numero_documento', 'email', 'telefono', 'direccion')
    if tipo == 'clientes':
        return seleccionar_campos(datos, campos)
    comercial = datos.get('datos_comerciales')
    campos_proveedor = ('ruc', 'razon_social', 'nombre_comercial', 'direccion', 'telefono', 'email', 'contacto')
    resultado = seleccionar_campos(datos, ('nombre',))
    if resultado.get('nombre') is None:
        resultado.pop('nombre', None)
    if 'datos_comerciales' in datos:
        if not isinstance(comercial, dict):
            raise BadRequest('datos_comerciales debe ser un objeto JSON.')
        resultado['datos_comerciales'] = seleccionar_campos(comercial, campos_proveedor)
    return resultado


@bp.post('/entrada', defaults={'tipo': None})
@bp.post('/entrada/<tipo>')
def recibir(tipo):
    local, origen, permiso, _id = identidad_externa()
    if tipo not in (None, 'clientes', 'proveedores'):
        raise NotFound()
    clave = request.headers.get('Idempotency-Key', '').strip()
    if not clave or len(clave) > 128:
        raise BadRequest('Envia Idempotency-Key con un maximo de 128 caracteres.')
    request.max_content_length = 32 * 1024
    entrada = request.get_json()
    if tipo is None:
        if not isinstance(entrada, dict) or entrada.get('tipo') not in ('clientes', 'proveedores'):
            raise BadRequest('Indica tipo: clientes o proveedores, y envia el registro en datos.')
        tipo, entrada = entrada['tipo'], entrada.get('datos')
    if permiso not in ('ambos', tipo):
        raise Forbidden('La clave no tiene permiso para enviar este tipo de registro.')
    datos = datos_visibles(tipo, entrada)
    item = Solicitud(id=str(uuid4()), id_local=local, origen=origen, tipo=tipo, clave=clave, datos=datos)
    db.session.add(item)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        anterior = db.session.scalar(select(Solicitud).filter_by(id_local=local, origen=origen, tipo=tipo, clave=clave))
        if anterior is None:
            raise
        original = next((evento['datos_anteriores'] for evento in anterior.eventos
                         if evento.get('accion') == 'corregir'), anterior.datos)
        if original != datos:
            raise Conflict('La clave de solicitud ya se uso con otros datos.')
        item = anterior
    return jsonify(estado(item)), 202 if item.estado == 'PENDIENTE' else 200


@bp.get('/entrada/estado/<uuid:identidad>')
def seguimiento(identidad):
    local, origen, permiso, _id = identidad_externa()
    if permiso not in ('clientes', 'proveedores', 'ambos'):
        raise Forbidden('Esta clave es de lectura.')
    item = db.session.scalar(select(Solicitud).filter_by(id=str(identidad), id_local=local, origen=origen))
    if item is None:
        raise NotFound('Solicitud no encontrada.')
    return jsonify(estado(item))


def _pagina_salida(tipo, posicion, limite):
    if tipo == 'clientes':
        filas = func.public.integracion_leer_clientes(posicion, limite + 1).table_valued(
            'id_cliente', 'nombre', 'tipo_persona', 'tipo_documento',
            'numero_documento', 'email', 'telefono', 'direccion',
        )
        campo_id, etiqueta_id = 'id_cliente', 'idCliente'
    else:
        filas = func.public.integracion_leer_proveedores(posicion, limite + 1).table_valued(
            'id_proveedor', 'nombre', 'datos_comerciales',
        )
        campo_id, etiqueta_id = 'id_proveedor', 'idProveedor'
    registros = db.session.execute(select(filas).order_by(filas.c[campo_id])).mappings().all()
    datos = []
    for registro in registros[:limite]:
        fila = dict(registro)
        if tipo == 'clientes':
            persona = inferir_persona(fila['tipo_documento'], fila['numero_documento'])
            if persona:
                fila['tipo_persona'] = persona
        fila[etiqueta_id] = f"BRB-{fila.pop(campo_id)}"
        canonico = json.dumps(fila, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
        datos.append({**fila, 'version': sha256(canonico.encode('utf8')).hexdigest()})
    hay_mas = len(registros) > limite
    return datos, {
        'hayMas': hay_mas,
        'siguienteCursor': str(registros[limite - 1][campo_id]) if hay_mas else None,
    }


def _posicion_salida(tipo, cursor):
    if not cursor:
        return None
    posicion = UUID(cursor) if tipo == 'clientes' else int(cursor)
    if str(posicion) != cursor or (tipo == 'proveedores' and not 1 <= posicion <= 2147483647):
        raise ValueError
    return posicion


@bp.get('/salida', defaults={'tipo': None})
@bp.get('/salida/clientes', defaults={'tipo': 'clientes'})
@bp.get('/salida/proveedores', defaults={'tipo': 'proveedores'})
def salida_catalogo(tipo):
    codigo = 200
    try:
        _local, _origen, permiso, id_clave = identidad_externa()
        conjunto = tipo is None
        autorizados = [recurso for recurso in ('clientes', 'proveedores')
                       if permiso in (f'leer_{recurso}', 'leer_ambos')]
        if conjunto:
            tipo = request.args.get('tipo')
            if len(request.args.getlist('tipo')) > 1 or tipo not in (None, 'clientes', 'proveedores'):
                raise BadRequest('Indica tipo clientes o proveedores.')
        recursos = [tipo] if tipo else autorizados
        if not recursos or any(recurso not in autorizados for recurso in recursos):
            alcance = f' de {tipo}' if tipo else ''
            raise Unauthorized(f'Clave de lectura{alcance} invalida.')
        cursores = {recurso: f'cursor_{recurso}' if conjunto else 'cursor' for recurso in recursos}
        try:
            limite = int(request.args.get('limite', '50'))
            parametros = ['limite', *cursores.values()]
            if not 1 <= limite <= 100 or any(len(request.args.getlist(k)) > 1 for k in parametros):
                raise ValueError
            posiciones = {
                recurso: _posicion_salida(recurso, request.args.get(parametro, ''))
                for recurso, parametro in cursores.items()
            }
        except ValueError:
            raise BadRequest('Indica un limite de 1 a 100 y un cursor valido.') from None
        permitido = db.session.scalar(select(func.public.integracion_consumir_lectura(
            id_clave, current_app.config['INTEGRACIONES_LECTURA_POR_MINUTO']
        )))
        db.session.commit()
        if not permitido:
            respuesta = jsonify(mensaje='Limite de solicitudes por minuto alcanzado.')
            codigo = 429
        else:
            datos, paginacion = {}, {}
            for recurso in recursos:
                datos[recurso], paginacion[recurso] = _pagina_salida(recurso, posiciones[recurso], limite)
            if conjunto:
                respuesta = jsonify(**datos, paginacion=paginacion)
            else:
                respuesta = jsonify(datos=datos[tipo], paginacion=paginacion[tipo])
    except (BadRequest, Unauthorized) as error:
        respuesta, codigo = jsonify(mensaje=error.description), error.code
    except SQLAlchemyError:
        db.session.rollback()
        respuesta, codigo = jsonify(mensaje='Directorio temporalmente no disponible.'), 503
    respuesta.headers['Cache-Control'] = 'no-store'
    if codigo == 429:
        respuesta.headers['Retry-After'] = str(60 - datetime.now(timezone.utc).second)
    return respuesta, codigo


def metadatos_clave(conector):
    return {
        'id': conector.id, 'nombre': conector.nombre, 'id_local': conector.id_local,
        'creado_en': conector.creado_en.isoformat(), 'creado_por': conector.creado_por,
        'revocado_en': conector.revocado_en.isoformat() if conector.revocado_en else None,
        'revocado_por': conector.revocado_por, 'permiso': conector.permiso,
        'vence_en': conector.vence_en.isoformat() if conector.vence_en else None,
    }


@bp.get('/mi-api/clave')
@admin
def listar_claves(_usuario):
    conectores = db.session.scalars(select(ClaveIntegracion)
                                    .order_by(ClaveIntegracion.creado_en.desc(), ClaveIntegracion.id)).all()
    respuesta = jsonify(
        claves=[metadatos_clave(conector) for conector in conectores],
        vigencia_dias=current_app.config['INTEGRACIONES_VIGENCIA_DIAS'],
        vigencia_max_dias=current_app.config['INTEGRACIONES_VIGENCIA_MAX_DIAS'],
    )
    respuesta.headers['Cache-Control'] = 'no-store'
    return respuesta


@bp.post('/mi-api/clave')
@admin
def generar_clave(usuario):
    local = local_actual()
    request.max_content_length = 1024
    datos = request.get_json(silent=True)
    nombre = datos.get('nombre') if isinstance(datos, dict) else None
    if not isinstance(nombre, str) or not 1 <= len(nombre.strip()) <= 80 or not nombre.isprintable():
        raise BadRequest('Indica un nombre de programa de hasta 80 caracteres.')
    permiso = datos.get('permiso')
    vigencia = datos.get('vigencia_dias')
    if permiso not in ('clientes', 'proveedores', 'ambos', 'leer_clientes', 'leer_proveedores', 'leer_ambos'):
        raise BadRequest('Indica explicitamente el permiso de la clave.')
    maximo = current_app.config['INTEGRACIONES_VIGENCIA_MAX_DIAS']
    if vigencia is not None and (type(vigencia) is not int or not 1 <= vigencia <= maximo):
        raise BadRequest(f'Indica una vigencia de 1 a {maximo} dias.')
    vence = datetime.now(timezone.utc) + timedelta(days=vigencia) if vigencia is not None else None
    nombre = nombre.strip()
    clave = token_urlsafe(32)
    identidad = str(uuid4())
    conector = ClaveIntegracion(
        id=identidad, id_local=local, nombre=nombre, origen=f'{nombre} ({identidad})',
        huella=sha256(clave.encode()).hexdigest(), creado_por=usuario, permiso=permiso, vence_en=vence,
    )
    db.session.add(conector)
    db.session.commit()
    respuesta = jsonify(**metadatos_clave(conector), clave=clave)
    respuesta.headers['Cache-Control'] = 'no-store'
    return respuesta, 201


@bp.delete('/mi-api/clave/<uuid:identidad>')
@admin
def revocar_clave(usuario, identidad):
    conector = db.session.scalar(select(ClaveIntegracion).filter_by(
        id=str(identidad),
    ).with_for_update())
    if conector is None:
        raise NotFound('No se encontro esa clave.')
    if conector.revocado_en is None:
        conector.revocado_en = datetime.now(timezone.utc)
        conector.revocado_por = usuario
        db.session.commit()
    return jsonify(metadatos_clave(conector))


@bp.get('/historial/consultas')
@admin
def historial_consultas(_usuario):
    filas_por_pagina = current_app.config['INTEGRACIONES_FILAS_POR_PAGINA']
    pagina = request.args.get('pagina', 1, type=int)
    if not 1 <= pagina <= 100000:
        raise BadRequest('Pagina no valida.')
    seleccion = select(ConsultaIntegracion)
    if request.args.get('activas') == '1':
        seleccion = seleccion.where(ConsultaIntegracion.estado.in_(('EN_COLA', 'REINTENTO')))
    por_revisar = request.args.get('por_revisar') == '1'
    en_curso = ConsultaIntegracion.estado.in_(('EN_COLA', 'REINTENTO'))
    if por_revisar:
        pendientes = select(Solicitud.id).where(
            Solicitud.consulta_id == ConsultaIntegracion.id,
            Solicitud.estado.in_(('PENDIENTE', 'ERROR')),
        ).exists()
        seleccion = seleccion.where(en_curso | pendientes).order_by(en_curso.desc().nulls_last())
    filas = db.session.scalars(seleccion.order_by(ConsultaIntegracion.fecha.desc(), ConsultaIntegracion.id.desc())
        .offset((pagina - 1) * filas_por_pagina).limit(filas_por_pagina + 1)).all()
    ids = [fila.id for fila in filas[:filas_por_pagina]]
    conteos = {}
    pendientes_por_tipo = {}
    if ids:
        for consulta_id, estado_item, tipo_item, cantidad in db.session.execute(
            select(Solicitud.consulta_id, Solicitud.estado, Solicitud.tipo, func.count()).where(
                Solicitud.consulta_id.in_(ids)
            ).group_by(Solicitud.consulta_id, Solicitud.estado, Solicitud.tipo)
        ):
            estados = conteos.setdefault(consulta_id, {})
            estados[estado_item] = estados.get(estado_item, 0) + cantidad
            if estado_item in ('PENDIENTE', 'ERROR'):
                tipos = pendientes_por_tipo.setdefault(consulta_id, {})
                tipos[tipo_item] = tipos.get(tipo_item, 0) + cantidad
    entradas_pendientes = {}
    if por_revisar:
        entradas_pendientes = dict(db.session.execute(
            select(Solicitud.tipo, func.count()).where(
                Solicitud.consulta_id.is_(None), Solicitud.estado.in_(('PENDIENTE', 'ERROR')),
            ).group_by(Solicitud.tipo)
        ).all())
    return jsonify(consultas=[{
        'id': fila.id, 'host': fila.host, 'usuario': fila.usuario,
        'fecha': fila.fecha.isoformat(), 'codigo': fila.codigo,
        'resumen': resumen_consulta_visible(fila),
        'estado': fila.estado or ('RESPONDIO' if fila.codigo == 200 else 'FALLIDA'),
        'intentos': fila.intentos, 'mensaje': fila.mensaje,
        'reintentar_en': fila.ejecutar_en.isoformat() if fila.estado == 'REINTENTO' else None, 'errores': fila.errores or [],
        'tiene_siguiente': fila.estado == 'RESPONDIO' and bool(fila.cursor),
        'puede_reanudar': fila.estado == 'FALLIDA' and bool(fila.cursor and fila.url),
        'paginas_guardadas': (fila.resumen or {}).get('_avance', {}).get('paginas', 0),
        'registros': conteos.get(fila.id, {}),
        'pendientes_por_tipo': pendientes_por_tipo.get(fila.id, {}),
    } for fila in filas[:filas_por_pagina]], hay_mas=len(filas) > filas_por_pagina, entradas_pendientes=entradas_pendientes,
          actualizacion_ms=current_app.config['INTEGRACIONES_PANTALLA_REFRESCO_MS'])


@bp.get('/historial/consultas/<uuid:identidad>')
@admin
def detalle_consulta(_usuario, identidad):
    consulta = db.session.get(ConsultaIntegracion, str(identidad))
    if consulta is None:
        raise NotFound('Consulta no encontrada.')
    pagina = request.args.get('pagina', 1, type=int)
    if not 1 <= pagina <= 100000:
        raise BadRequest('Pagina no valida.')
    limite = current_app.config['INTEGRACIONES_FILAS_POR_PAGINA']
    filas = db.session.scalars(select(Solicitud).filter_by(consulta_id=consulta.id)
        .order_by(Solicitud.recibido_en, Solicitud.id).offset((pagina - 1) * limite).limit(limite + 1)).all()
    respuesta = jsonify(
        registros=[detalle(fila) for fila in filas[:limite]], hay_mas=len(filas) > limite,
        respuesta={'resumen': resumen_consulta_visible(consulta), 'errores': consulta.errores or [],
                   'datos': [{'tipo': fila.tipo, **fila.datos} for fila in filas[:limite]],
                   'hay_mas': bool(consulta.cursor)},
    )
    respuesta.headers['Cache-Control'] = 'no-store'
    return respuesta


def resumen_consulta_visible(consulta):
    resumen = consulta.resumen or {}
    return {tipo: resumen[tipo] for tipo in ('clientes', 'proveedores') if tipo in resumen} or None


def cifrado_consultas():
    secreto = current_app.secret_key
    if not secreto:
        raise ServiceUnavailable('El servidor no esta configurado para proteger la clave externa.')
    if isinstance(secreto, str):
        secreto = secreto.encode('utf8')
    llave = digest(secreto, b'barbarito:integraciones:clave-externa:v1', 'sha256')
    return Fernet(urlsafe_b64encode(llave))


@bp.post('/consultar')
@admin
def consultar_externa(usuario):
    request.max_content_length = 8192
    entrada = request.get_json()
    if not isinstance(entrada, dict):
        raise BadRequest('Indica la URL del recurso del otro programa.')
    url, tipo = entrada.get('url'), entrada.get('tipo')
    todas_paginas = entrada.get('todas_paginas', False)
    if type(todas_paginas) is not bool:
        raise BadRequest('Indica si deseas descargar todas las paginas.')
    clave = entrada.get('clave', '')
    if not isinstance(clave, str) or len(clave) > 2048 or any(not 33 <= ord(c) <= 126 for c in clave):
        raise BadRequest('Indica una clave valida, sin espacios ni el prefijo Bearer.')
    clave_cifrada = None
    anterior_id = entrada.get('anterior')
    if anterior_id is not None:
        if not isinstance(anterior_id, str) or len(anterior_id) != 36:
            raise BadRequest('Identificador de consulta no valido.')
        anterior = db.session.get(ConsultaIntegracion, anterior_id)
        if anterior is None or anterior.estado != 'RESPONDIO' or not anterior.cursor or not anterior.url:
            raise NotFound('La consulta no tiene una pagina siguiente.')
        url = url_con_cursor(anterior.url, anterior.cursor)
        tipo = anterior.tipo
        clave_cifrada = anterior.clave_cifrada
    if not isinstance(url, str) or not 1 <= len(url) <= 2048:
        raise BadRequest('Ingresa una URL valida.')
    if tipo not in (None, 'clientes', 'proveedores'):
        raise BadRequest('El tipo de la lista es invalido.')
    destino, host = external.url_https(url)
    if clave:
        clave_cifrada = cifrado_consultas().encrypt((host + '\0' + clave).encode('ascii')).decode('ascii')
    trabajo = ConsultaIntegracion(id=str(uuid4()), host=host, usuario=usuario, url=destino.geturl(),
        tipo=tipo, clave_cifrada=clave_cifrada, id_local=local_actual(), estado='EN_COLA', codigo=0, ejecutar_en=func.now())
    if todas_paginas:
        trabajo.resumen = {'todas_paginas': True}
    db.session.add(trabajo)
    db.session.commit()
    return jsonify(id=trabajo.id, estado=trabajo.estado), 202


def url_con_cursor(url, cursor):
    partes = urlsplit(url)
    parametros = [(nombre, valor) for nombre, valor in parse_qsl(partes.query, keep_blank_values=True)
                  if nombre != 'cursor']
    return partes._replace(query=urlencode([*parametros, ('cursor', cursor)])).geturl()


@bp.post('/consultar/<uuid:identidad>/reanudar')
@admin
def reanudar_consulta(_usuario, identidad):
    request.max_content_length = 8192
    entrada = request.get_json(silent=True)
    if entrada is None:
        entrada = {}
    if not isinstance(entrada, dict) or set(entrada) - {'clave'}:
        raise BadRequest('Envía solo la clave externa si necesitas renovarla.')
    clave = entrada.get('clave', '')
    if not isinstance(clave, str) or len(clave) > 2048 or any(not 33 <= ord(c) <= 126 for c in clave):
        raise BadRequest('Indica una clave válida, sin espacios ni el prefijo Bearer.')
    trabajo = db.session.scalar(select(ConsultaIntegracion).filter_by(
        id=str(identidad), id_local=local_actual(),
    ).with_for_update())
    if trabajo is None:
        raise NotFound('Consulta no encontrada.')
    if trabajo.estado != 'FALLIDA' or not trabajo.url or not trabajo.cursor:
        raise Conflict('La consulta no tiene un avance guardado para reanudar.')
    if clave:
        _, host = external.url_https(trabajo.url)
        trabajo.clave_cifrada = cifrado_consultas().encrypt((host + '\0' + clave).encode('ascii')).decode('ascii')
    resumen = trabajo.resumen or {}
    trabajo.resumen = {**resumen, '_avance': {**resumen.get('_avance', {}), 'fallos': 0}}
    trabajo.estado, trabajo.codigo, trabajo.mensaje = 'EN_COLA', 0, None
    trabajo.ejecutar_en = func.now()
    db.session.commit()
    return jsonify(id=trabajo.id, estado=trabajo.estado), 202


def ejecutar_consulta(trabajo, *, por_pagina=False):
    url = url_con_cursor(trabajo.url, trabajo.cursor) if por_pagina and trabajo.cursor else trabajo.url
    tipo = trabajo.tipo
    destino = urlsplit(url)
    es_acadesys = destino.hostname == current_app.config['ACADESYS_API_HOST'] and acadesys.corresponde(destino.path)
    if trabajo.clave_cifrada:
        try:
            secreto = cifrado_consultas().decrypt(trabajo.clave_cifrada.encode('ascii'), ttl=current_app.config['INTEGRACIONES_CREDENCIAL_TTL_SEGUNDOS']).decode('ascii')
            host, _, token = secreto.partition('\0')
            if host != external.url_https(url)[1] or not token:
                raise InvalidToken
        except InvalidToken:
            raise BadRequest('La clave externa caducó o no es válida. Usa una clave nueva para reanudar o volver a consultar.') from None
    else:
        token = current_app.config.get('ACADESYS_API_TOKEN', '') if es_acadesys else ''
    if es_acadesys and not token:
        raise ServiceUnavailable('Falta configurar la clave de lectura de AcadeSys en el servidor.')
    guardado = trabajo.resumen or {}
    vistos = set(guardado.get('_avance', {}).get('cursores', [])) if por_pagina else set()
    vistos.update(valor for nombre, valor in parse_qsl(destino.query) if nombre == 'cursor')
    todas = guardado.get('todas_paginas') is True
    resumen = {tipo: dict(guardado[tipo]) for tipo in ('clientes', 'proveedores') if tipo in guardado} if por_pagina else {}
    errores = list(trabajo.errores or []) if por_pagina else []
    total = 0
    for _ in range(1 if por_pagina else current_app.config['INTEGRACIONES_MAX_PAGINAS']):
        while True:
            try:
                host, _ruta, respuesta = external.consultar(url, token)
                break
            except external.RespuestaDemasiadoGrande:
                reducida = acadesys.reducir_pagina(url) if es_acadesys else None
                if reducida is None:
                    raise
                url = reducida
                trabajo.url = acadesys.reducir_pagina(trabajo.url)
        if es_acadesys:
            colecciones, cursor = acadesys.leer(respuesta)
        else:
            colecciones = external.separar(respuesta, tipo)
            cursor = external.cursor_siguiente(respuesta) if todas else None
        registrar_pagina(trabajo, host, colecciones, es_acadesys, resumen, errores, masiva=todas)
        db.session.flush()
        total += sum(map(len, colecciones.values()))
        if not todas or not cursor:
            return resumen, errores, cursor
        if cursor in vistos:
            raise external.BadGateway('La API externa repitio un cursor de paginacion.')
        if por_pagina:
            return resumen, errores, cursor
        if total >= current_app.config['INTEGRACIONES_MAX_REGISTROS_TRABAJO']:
            break
        vistos.add(cursor)
        url = url_con_cursor(url, cursor)
    return resumen, errores, cursor


def registrar_pagina(trabajo, host, colecciones, es_acadesys, resumen, errores, *, masiva):
    origen = host[:120]
    for nombre, filas in colecciones.items():
        conteo = resumen.setdefault(nombre, {'recibidos': 0, 'nuevos': 0, 'repetidos': 0,
                                            'cambios': 0, 'invalidos': 0, 'duplicados_respuesta': 0})
        inicio = conteo['recibidos'] + 1
        conteo['recibidos'] += len(filas)
        vistos = set()
        pendientes = []
        for indice, fila in enumerate(filas, inicio):
            try:
                if es_acadesys:
                    cliente, identidad, version = acadesys.mapear(fila)
                    datos = clientes.validar(cliente)
                    datos['acadesys'] = {'idCliente': identidad, 'version': version}
                    if not inferir_persona(datos['tipo_documento'], datos['numero_documento']):
                        datos.pop('tipo_persona', None)
                else:
                    datos = datos_visibles(nombre, fila)
                    if nombre == 'clientes':
                        datos = clientes.validar(datos)
                if not datos:
                    raise BadRequest('El registro no contiene campos reconocidos.')
                huella = json.dumps(datos, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
                if huella in vistos:
                    conteo['duplicados_respuesta'] += 1
                    continue
                item = Solicitud(id=str(uuid4()), id_local=trabajo.id_local, origen=origen, tipo=nombre,
                                 clave=f'consulta:{trabajo.id}:{indice}', datos=datos, consulta_id=trabajo.id)
                if masiva:
                    modo, id_registro = 'POR_COMPARAR', None
                elif nombre == 'clientes':
                    modo, id_registro, _, _ = candidato_cliente(item)
                else:
                    ruc = (datos.get('datos_comerciales') or {}).get('ruc')
                    modo = 'YA_REGISTRADO' if ruc and catalogo.ruc_proveedor_repetido(ruc) else 'NUEVO'
                    id_registro = None
            except (BadRequest, Conflict) as error:
                conteo['invalidos'] += 1
                if len(errores) < 200:
                    errores.append({'tipo': nombre, 'fila': indice, 'mensaje': error.description})
                continue
            vistos.add(huella)
            item.estado = 'YA_REGISTRADO' if modo == 'YA_REGISTRADO' else 'PENDIENTE'
            if modo == 'YA_REGISTRADO':
                item.id_registro = id_registro
                item.mensaje = 'Ya registrado en el catalogo.'
            item.eventos = [{
                'usuario': trabajo.usuario, 'fecha': datetime.now(timezone.utc).isoformat(),
                'accion': 'consultar', 'estado': item.estado,
                'mensaje': item.mensaje or 'Recibido desde la API externa.',
            }]
            if masiva:
                pendientes.append({
                    'id': item.id, 'id_local': item.id_local, 'origen': item.origen, 'tipo': item.tipo,
                    'clave': item.clave, 'datos': item.datos, 'consulta_id': item.consulta_id,
                    'estado': item.estado, 'eventos': item.eventos,
                })
            else:
                db.session.add(item)
            campo = {'NUEVO': 'nuevos', 'ACTUALIZAR': 'cambios', 'YA_REGISTRADO': 'repetidos',
                     'POR_COMPARAR': 'por_comparar'}[modo]
            conteo[campo] = conteo.get(campo, 0) + 1
        filas_por_insercion = current_app.config['INTEGRACIONES_FILAS_POR_INSERCION']
        for inicio_lote in range(0, len(pendientes), filas_por_insercion):
            db.session.execute(insert(Solicitud.__table__).values(pendientes[inicio_lote:inicio_lote + filas_por_insercion]))


def procesar_consulta():
    trabajo = db.session.scalar(select(ConsultaIntegracion).where(
        ConsultaIntegracion.estado.in_(('EN_COLA', 'REINTENTO')),
        ConsultaIntegracion.ejecutar_en <= func.now(),
    ).order_by(ConsultaIntegracion.ejecutar_en, ConsultaIntegracion.id).limit(1)
      .with_for_update(skip_locked=True))
    if trabajo is None:
        db.session.rollback()
        return False
    masiva = (trabajo.resumen or {}).get('todas_paginas') is True
    avance = (trabajo.resumen or {}).get('_avance', {})
    if masiva and avance.get('listo_aplicar'):
        trabajo.resumen = {**(resumen_consulta_visible(trabajo) or {}), '_avance': {'paginas': avance['paginas']}}
        return finalizar_consulta(trabajo, masiva=True)
    trabajo.intentos += 1
    try:
        with db.session.begin_nested():
            resumen, errores, cursor = ejecutar_consulta(trabajo, por_pagina=masiva)
    except HTTPException as error:
        trabajo.codigo = error.code
        trabajo.mensaje = error.description
        fallos = avance.get('fallos', 0) + 1 if masiva else trabajo.intentos
        if masiva:
            trabajo.resumen = {**trabajo.resumen, '_avance': {**avance, 'fallos': fallos}}
        if isinstance(error, (external.FalloTemporal, external.GatewayTimeout)) and fallos < current_app.config['INTEGRACIONES_CONSULTA_INTENTOS']:
            trabajo.estado = 'REINTENTO'
            demora = current_app.config['INTEGRACIONES_REINTENTO_SEGUNDOS'] * fallos
            trabajo.ejecutar_en = datetime.now(timezone.utc) + timedelta(seconds=demora)
        else:
            trabajo.estado = 'FALLIDA'
            trabajo.ejecutar_en = None
            if not (masiva and trabajo.cursor):
                trabajo.url = None
                trabajo.clave_cifrada = None
    else:
        trabajo.resumen, trabajo.errores, trabajo.cursor = resumen, errores, cursor
        if masiva:
            paginas = avance.get('paginas', 0) + 1
            total = sum(grupo['recibidos'] for grupo in resumen.values())
            sigue = (cursor and paginas < current_app.config['INTEGRACIONES_MAX_PAGINAS']
                     and total < current_app.config['INTEGRACIONES_MAX_REGISTROS_TRABAJO'])
            trabajo.resumen = {**resumen, 'todas_paginas': True, '_avance': {
                'paginas': paginas, 'cursores': [*avance.get('cursores', []), cursor] if sigue else [],
                'fallos': 0, 'listo_aplicar': not sigue,
            }}
            trabajo.estado, trabajo.codigo, trabajo.mensaje = 'EN_COLA', 200, None
            trabajo.ejecutar_en = func.now()
            db.session.commit()
            return True
        return finalizar_consulta(trabajo, masiva=False)
    db.session.commit()
    return True


def finalizar_consulta(trabajo, *, masiva):
    trabajo.estado, trabajo.codigo, trabajo.mensaje = 'RESPONDIO', 200, None
    trabajo.ejecutar_en = None
    if masiva and 'clientes' in trabajo.resumen:
        try:
            with db.session.begin_nested():
                aplicada = lotes.aplicar(trabajo.id, trabajo.id_local, trabajo.usuario)
            trabajo.resumen = {**trabajo.resumen, 'clientes': {
                **trabajo.resumen['clientes'], 'aplicacion': aplicada,
            }}
        except SQLAlchemyError as error:
            current_app.logger.warning('Aplicación automática de integración fallida (%s).', type(error).__name__)
            trabajo.mensaje = 'La consulta se recibió. No se pudo aplicar el lote automáticamente.'
            trabajo.resumen = {**trabajo.resumen, 'clientes': {
                **trabajo.resumen['clientes'], 'aplicacion_error': True,
            }}
    if not trabajo.cursor:
        trabajo.url = None
        trabajo.clave_cifrada = None
    db.session.commit()
    return True


@bp.get('/bandeja')
@admin
def bandeja(_usuario):
    filas_por_pagina = current_app.config['INTEGRACIONES_FILAS_POR_PAGINA']
    filtro = request.args.get('estado', 'PENDIENTE')
    pagina = request.args.get('pagina', 1, type=int)
    if filtro not in ('PENDIENTE', 'ERROR', 'AGREGADO', 'DESCARTADO', 'ACTUALIZADO', 'YA_REGISTRADO', 'TODOS', 'POR_REVISAR') or pagina < 1:
        raise BadRequest('Filtro o pagina no validos.')
    tipo = request.args.get('tipo')
    if tipo not in (None, 'clientes', 'proveedores'):
        raise BadRequest('Tipo de registros no valido.')
    consulta = request.args.get('consulta')
    persona = request.args.get('persona')
    if persona not in (None, 'NATURAL', 'JURIDICA', 'SIN_CLASIFICAR') or (persona and tipo != 'clientes'):
        raise BadRequest('Tipo de persona no valido.')
    seleccion = select(Solicitud)
    if tipo:
        seleccion = seleccion.filter_by(tipo=tipo)
    if consulta == 'entrada':
        seleccion = seleccion.filter(Solicitud.consulta_id.is_(None))
    elif consulta:
        try:
            consulta = str(UUID(consulta))
        except ValueError:
            raise BadRequest('Identificador de consulta no valido.') from None
        seleccion = seleccion.filter_by(consulta_id=consulta)
    if persona:
        documento = Solicitud.datos['tipo_documento'].as_string()
        numero = Solicitud.datos['numero_documento'].as_string()
        acadesys_sin_persona = Solicitud.datos['acadesys']['idCliente'].as_string().is_not(None) & (
            numero.is_(None) | ((documento == 'RUC') & func.substr(numero, 1, 2).not_in(('10', '15', '20')))
        )
        valor = case((acadesys_sin_persona, None), else_=Solicitud.datos['tipo_persona'].as_string())
        if persona == 'SIN_CLASIFICAR':
            seleccion = seleccion.where(valor.is_(None) | valor.not_in(('NATURAL', 'JURIDICA')))
        else:
            seleccion = seleccion.where(valor == persona)
    if filtro == 'POR_REVISAR':
        seleccion = seleccion.where(Solicitud.estado.in_(('PENDIENTE', 'ERROR')))
    elif filtro != 'TODOS':
        seleccion = seleccion.filter_by(estado=filtro)
    filas = db.session.scalars(seleccion.order_by(Solicitud.recibido_en.desc(), Solicitud.id.desc())
                              .offset((pagina - 1) * filas_por_pagina).limit(filas_por_pagina + 1)).all()
    categorias = catalogo.listar_categorias_producto() if any(f.tipo == 'proveedores' for f in filas[:filas_por_pagina]) else []
    return jsonify(solicitudes=[detalle(f, comparar=True) for f in filas[:filas_por_pagina]], hay_mas=len(filas) > filas_por_pagina,
                   categorias=[dict(c) for c in categorias if c['activo']])


@bp.post('/bandeja/lotes/<uuid:consulta>')
@admin
def aplicar_lote_clientes(usuario, consulta):
    try:
        resultado = lotes.aplicar(str(consulta), local_actual(), usuario)
        trabajo = db.session.get(ConsultaIntegracion, str(consulta))
        resumen = trabajo.resumen or {}
        clientes_resumen = {**resumen.get('clientes', {}), 'aplicacion': resultado}
        clientes_resumen.pop('aplicacion_error', None)
        trabajo.resumen = {**resumen, 'clientes': clientes_resumen}
        trabajo.mensaje = None
        db.session.commit()
    except IntegrityError as error:
        db.session.rollback()
        raise Conflict('El catalogo cambio mientras se aplicaba el lote. Revisa y vuelve a intentar.') from error
    return jsonify(resultado)


@bp.patch('/bandeja/<uuid:identidad>')
@admin
def corregir_cliente(usuario, identidad):
    item = db.session.scalar(select(Solicitud).filter_by(id=str(identidad), id_local=local_actual(),
        tipo='clientes').with_for_update())
    if item is None:
        raise NotFound('Solicitud de cliente no encontrada.')
    if item.estado not in ('PENDIENTE', 'ERROR'):
        raise Conflict('La solicitud ya fue resuelta.')
    entrada = request.get_json()
    if not isinstance(entrada, dict) or set(entrada) - set(CAMPOS_ACTUALIZABLES):
        raise BadRequest('Envía solo los campos editables del cliente.')
    datos = {**item.datos, **seleccionar_campos(entrada, CAMPOS_ACTUALIZABLES)}
    if datos.get('tipo_persona') == '':
        datos.pop('tipo_persona')
    validos = lotes.validar_cliente(datos, exige_clasificacion=bool(datos.get('acadesys')))
    corregidos = [campo for campo in CAMPOS_ACTUALIZABLES if item.datos.get(campo) != validos[campo]]
    item.eventos = [*item.eventos, {'usuario': usuario, 'fecha': datetime.now(timezone.utc).isoformat(),
        'accion': 'corregir', 'estado': 'PENDIENTE', 'mensaje': 'Datos corregidos en la bandeja.',
        'campos': corregidos, 'datos_anteriores': item.datos}]
    item.datos = {**datos, **validos}
    item.estado, item.mensaje = 'PENDIENTE', None
    respuesta = detalle(item, comparar=True)
    db.session.commit()
    return jsonify(respuesta)


@bp.post('/bandeja/<uuid:identidad>/resolver-conflicto')
@admin
def resolver_conflicto(usuario, identidad):
    entrada = request.get_json()
    if not isinstance(entrada, dict) or entrada.get('decision') not in ('mismo_cliente', 'personas_distintas'):
        raise BadRequest('Selecciona cómo resolver el conflicto de identidad.')
    item = db.session.scalar(select(Solicitud).filter_by(
        id=str(identidad), id_local=local_actual(), tipo='clientes',
    ).with_for_update())
    if item is None:
        raise NotFound('Solicitud de cliente no encontrada.')
    if not item.consulta_id or item.estado not in ('PENDIENTE', 'ERROR'):
        raise Conflict('La solicitud no tiene un conflicto pendiente.')
    datos = lotes.validar_cliente(item.datos, exige_clasificacion=bool(item.datos.get('acadesys')))
    _, identidad_actual, cambios, nuevos = candidato_cliente(item, bloquear=True)
    if ('nombre' not in cambios or {'tipo_persona', 'tipo_documento', 'numero_documento'} & cambios.keys()
            or entrada.get('revision') != identificar_revision(identidad_actual, cambios)):
        raise Conflict('El conflicto cambió. Vuelve a abrir el detalle y revisa los datos.')
    actual = clientes.obtener(item.id_local, identidad_actual)
    try:
        if entrada['decision'] == 'mismo_cliente':
            registro = clientes.actualizar_integracion(identidad_actual, nuevos)
            item.estado, item.mensaje = 'ACTUALIZADO', 'Identidad confirmada y cliente actualizado.'
        else:
            documento_correcto = entrada.get('documento_existente')
            corregido = lotes.validar_cliente({
                'nombre': actual['nombre'], 'tipo_persona': actual['tipo_persona'],
                'tipo_documento': actual['tipo_documento'], 'numero_documento': documento_correcto,
            })
            if (corregido['tipo_persona'] != actual['tipo_persona']
                    or clientes.por_documento(corregido['tipo_documento'], corregido['numero_documento'])):
                raise Conflict('El documento de la ficha existente debe corresponder a esa persona y estar libre.')
            clientes.actualizar_integracion(identidad_actual, {**actual,
                'numero_documento': corregido['numero_documento']})
            registro = clientes.crear(item.id_local, datos, commit=False)['id_cliente']
            item.estado, item.mensaje = 'AGREGADO', 'Documento existente corregido y cliente nuevo incorporado.'
        item.id_registro = str(registro)
        item.revisado_en = datetime.now(timezone.utc)
        item.revisado_por = usuario
        item.eventos = [*item.eventos, {
            'usuario': usuario, 'fecha': item.revisado_en.isoformat(), 'accion': entrada['decision'],
            'estado': item.estado, 'mensaje': item.mensaje, 'ficha_anterior': actual,
            'campos': list(cambios) if entrada['decision'] == 'mismo_cliente' else ['numero_documento'],
        }]
        db.session.commit()
    except IntegrityError as error:
        db.session.rollback()
        raise Conflict('El documento ya está en uso o la ficha cambió. Revisa los datos otra vez.') from error
    except (BadRequest, Conflict):
        db.session.rollback()
        raise
    return jsonify(detalle(item))


@bp.post('/bandeja/<uuid:identidad>')
@admin
def revisar(usuario, identidad):
    datos = request.get_json()
    if not isinstance(datos, dict) or datos.get('accion') not in ('agregar', 'actualizar', 'descartar'):
        raise BadRequest('Elige agregar, actualizar o descartar.')
    item = db.session.scalar(select(Solicitud).filter_by(id=str(identidad)).with_for_update())
    if item is None:
        raise NotFound('Solicitud no encontrada.')
    if item.estado not in ('PENDIENTE', 'ERROR'):
        raise Conflict('La solicitud ya fue resuelta.')
    item.revisado_por = usuario
    item.revisado_en = datetime.now(timezone.utc)
    campos = []
    if datos['accion'] == 'descartar':
        item.estado, item.mensaje = 'DESCARTADO', 'Descartado por administracion.'
    else:
        try:
            with db.session.begin_nested():
                accion = datos['accion']
                estado_final, mensaje = 'AGREGADO', 'Registro incorporado.'
                if item.tipo == 'clientes':
                    if item.consulta_id:
                        lotes.validar_cliente(item.datos, exige_clasificacion=bool(item.datos.get('acadesys')))
                        if item.estado == 'PENDIENTE' and item.mensaje:
                            raise Conflict('Guarda una corrección de la solicitud antes de incorporarla al directorio.')
                    modo, identidad_cliente, cambios, nuevos = candidato_cliente(item, bloquear=True)
                    if item.consulta_id:
                        proteger_identidad(cambios)
                    if modo == 'YA_REGISTRADO':
                        registro = identidad_cliente
                        estado_final, mensaje = 'YA_REGISTRADO', 'Cliente ya registrado.'
                    elif accion == 'actualizar':
                        if modo != 'ACTUALIZAR' or datos.get('revision') != identificar_revision(identidad_cliente, cambios):
                            raise Conflict('Los datos cambiaron. Abre el detalle y revisa la actualizacion otra vez.')
                        registro = clientes.actualizar_integracion(identidad_cliente, clientes.validar(nuevos))
                        estado_final, mensaje = 'ACTUALIZADO', 'Cliente actualizado en el directorio.'
                        campos = list(cambios)
                    elif modo == 'ACTUALIZAR':
                        raise Conflict('Este cliente ya existe. Usa Actualizar para confirmar los cambios.')
                    else:
                        alta = item.datos
                        if requiere_clasificacion(item):
                            persona = datos.get('tipo_persona')
                            if persona not in ('NATURAL', 'JURIDICA'):
                                raise BadRequest('Selecciona el tipo de persona antes de agregar este cliente.')
                            alta = {**alta, 'tipo_persona': persona}
                        registro = clientes.crear(item.id_local, alta, commit=False)['id_cliente']
                else:
                    if accion != 'agregar':
                        raise BadRequest('Solo puedes actualizar clientes desde integraciones.')
                    proveedor = {**item.datos, 'ids_categorias': datos.get('ids_categorias')}
                    resultado, codigo = crear_proveedor_catalogo(usuario, proveedor, commit=False)
                    if codigo != 201:
                        raise BadRequest(resultado['mensaje'])
                    registro = resultado['id_proveedor']
            item.id_registro = str(registro)
            item.estado, item.mensaje = estado_final, mensaje
        except (BadRequest, Conflict) as error:
            item.estado, item.mensaje = 'ERROR', error.description
        except IntegrityError:
            item.estado, item.mensaje = 'ERROR', 'El registro ya existe o no cumple las restricciones del catalogo.'
    item.eventos = [*item.eventos, {
        'usuario': usuario, 'fecha': item.revisado_en.isoformat(), 'accion': datos['accion'],
        'estado': item.estado, 'mensaje': item.mensaje,
        'campos': campos if item.estado == 'ACTUALIZADO' else [],
    }]
    db.session.commit()
    return jsonify(detalle(item))
