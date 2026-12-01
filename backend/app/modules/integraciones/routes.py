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


# Prepara un enlace que continúa desde el cursor indicado.
def url_con_cursor(url, cursor):
    # Separa el enlace en sus partes, como el servidor, la ruta y las opciones.
    partes = urlsplit(url)
    # Lee las opciones que ya venían en el enlace, incluso las que están vacías.
    parametros = [(nombre, valor) for nombre, valor in parse_qsl(partes.query, keep_blank_values=True)
                  # Quita el cursor anterior para que el enlace tenga un solo cursor.
                  if nombre != 'cursor']
    # Agrega el cursor nuevo y devuelve el enlace listo para consultar.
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


# Lee un trabajo de integración. por_pagina indica si esta ejecución debe leer solo una página.
def ejecutar_consulta(trabajo, *, por_pagina=False):
    # Si ya hay un cursor guardado, lo agrega al enlace para retomar desde ese punto.
    url = url_con_cursor(trabajo.url, trabajo.cursor) if por_pagina and trabajo.cursor else trabajo.url
    # Lee si el trabajo pide clientes, proveedores o una respuesta con ambos.
    tipo = trabajo.tipo
    # Separa el enlace para identificar el servidor, la ruta y las opciones.
    destino = urlsplit(url)
    # Reconoce AcadeSys solo si coinciden su dominio configurado y una ruta de clientes conocida.
    es_acadesys = destino.hostname == current_app.config['ACADESYS_API_HOST'] and acadesys.corresponde(destino.path)
    # Comprueba si el trabajo tiene una clave externa almacenada de forma cifrada.
    if trabajo.clave_cifrada:
        # Intenta recuperar esa clave y comprobar que todavía se puede usar.
        try:
            # Descifra la clave. El TTL es el tiempo máximo durante el cual se acepta la credencial guardada.
            secreto = cifrado_consultas().decrypt(trabajo.clave_cifrada.encode('ascii'), ttl=current_app.config['INTEGRACIONES_CREDENCIAL_TTL_SEGUNDOS']).decode('ascii')
            # Separa el servidor y la clave. Se habían guardado juntos para asociar la clave a ese servidor.
            host, _, token = secreto.partition('\0')
            # Comprueba que el servidor coincide con el enlace actual y que la clave tiene contenido.
            if host != external.url_https(url)[1] or not token:
                # Considera inválida la credencial si la comprobación falla.
                raise InvalidToken
        # Captura una credencial inválida o que ya caducó.
        except InvalidToken:
            # Informa que hace falta una clave nueva para volver a consultar o reanudar.
            raise BadRequest('La clave externa caducó o no es válida. Usa una clave nueva para reanudar o volver a consultar.') from None
    # Entra aquí si el trabajo no tiene una clave externa guardada.
    else:
        # AcadeSys puede usar la clave configurada en el servidor. Los demás orígenes quedan sin clave.
        token = current_app.config.get('ACADESYS_API_TOKEN', '') if es_acadesys else ''
    # Comprueba que AcadeSys tenga una clave antes de consultar.
    if es_acadesys and not token:
        # Avisa que falta configurar la clave de lectura. En ese caso no sale ninguna petición externa.
        raise ServiceUnavailable('Falta configurar la clave de lectura de AcadeSys en el servidor.')
    # Recupera el resumen persistido del trabajo. Una consulta nueva puede tenerlo vacío.
    guardado = trabajo.resumen or {}
    # Si se lee página por página, carga los cursores guardados para detectar repeticiones.
    vistos = set(guardado.get('_avance', {}).get('cursores', [])) if por_pagina else set()
    # Añade el cursor con el que inicia esta petición, si el enlace trae uno.
    vistos.update(valor for nombre, valor in parse_qsl(destino.query) if nombre == 'cursor')
    # Comprueba si el trabajo está configurado para seguir las páginas disponibles.
    todas = guardado.get('todas_paginas') is True
    # Copia los conteos de clientes y proveedores ya guardados para seguir sumando desde ese avance.
    resumen = {tipo: dict(guardado[tipo]) for tipo in ('clientes', 'proveedores') if tipo in guardado} if por_pagina else {}
    # Recupera los errores de filas anteriores si se está retomando un trabajo por páginas.
    errores = list(trabajo.errores or []) if por_pagina else []
    # Inicia el contador de filas leídas durante esta ejecución.
    total = 0
    # El worker procesa una página por ejecución. La lectura de varias páginas tiene un máximo
    # configurable.
    for _ in range(1 if por_pagina else current_app.config['INTEGRACIONES_MAX_PAGINAS']):
        # Este bucle permite volver a pedir la misma página cuando hace falta reducir su tamaño.
        while True:
            # Intenta hacer la petición HTTP con el enlace y la clave preparados.
            try:
                # Llama a consultar. Recibe el servidor, la ruta y el contenido JSON ya leído.
                host, _ruta, respuesta = external.consultar(url, token)
                # Sale del bucle de reintento cuando recibe una respuesta utilizable.
                break
            # Entra aquí si la respuesta individual superó el máximo de bytes permitido.
            except external.RespuestaDemasiadoGrande:
                # Solo intenta reducir el tamaño para AcadeSys, porque conocemos su contrato de paginación.
                reducida = acadesys.reducir_pagina(url) if es_acadesys else None
                # Comprueba si el enlace se pudo ajustar. Por ejemplo, ya no se puede reducir cuando el límite es
                # 1.
                if reducida is None:
                    # Si no se puede ajustar, vuelve a lanzar el error. El worker registra el fallo del trabajo.
                    raise
                # El cursor identifica la última fila recibida. Cambiar el límite conserva esa posición.
                # Usa el enlace con menos registros y vuelve a pedir la página desde el mismo cursor.
                url = reducida
                # Aplica también el límite reducido al enlace base del trabajo para usarlo en las siguientes
                # páginas.
                trabajo.url = acadesys.reducir_pagina(trabajo.url)
        # Comprueba si debe interpretar la respuesta con el formato de AcadeSys.
        if es_acadesys:
            # Obtiene la lista de clientes y el cursor que envió AcadeSys para continuar.
            colecciones, cursor = acadesys.leer(respuesta)
        # Entra aquí para interpretar una respuesta de una API genérica.
        else:
            # Separa las listas de clientes o proveedores según los campos que llegaron.
            colecciones = external.separar(respuesta, tipo)
            # Busca un cursor en una respuesta genérica solo cuando se pidió seguir las páginas.
            cursor = external.cursor_siguiente(respuesta) if todas else None
        # Valida y prepara las filas de la página. También actualiza los conteos y los errores.
        registrar_pagina(trabajo, host, colecciones, es_acadesys, resumen, errores, masiva=todas)
        # Envía a PostgreSQL los cambios pendientes de la sesión. El worker confirma la transacción
        # después.
        db.session.flush()
        # Suma las filas recibidas de todas las colecciones de esta página.
        total += sum(map(len, colecciones.values()))
        # Comprueba si se pidió una sola página o si el origen ya no ofrece otra.
        if not todas or not cursor:
            # Devuelve el resumen, los errores y el cursor, que puede venir vacío.
            return resumen, errores, cursor
        # Detecta si el origen volvió a enviar un cursor que ya se había visto.
        if cursor in vistos:
            # Detiene la lectura para evitar que el trabajo se quede dando vueltas por las mismas páginas.
            raise external.BadGateway('La API externa repitio un cursor de paginacion.')
        # Comprueba si esta ejecución del worker está limitada a una página.
        if por_pagina:
            # Devuelve la página preparada. El worker guarda sus filas y el cursor en la misma transacción.
            return resumen, errores, cursor
        # En la lectura de varias páginas, comprueba el umbral de registros configurado para el trabajo.
        if total >= current_app.config['INTEGRACIONES_MAX_REGISTROS_TRABAJO']:
            # Sale del bucle si ya alcanzó ese umbral.
            break
        # Recuerda el cursor nuevo para poder detectar si el origen lo vuelve a enviar.
        vistos.add(cursor)
        # Construye el enlace con el cursor para la próxima petición.
        url = url_con_cursor(url, cursor)
    # Retain the cursor for a subsequent job when the configured work limit is reached.
    # Devuelve lo recibido y el cursor pendiente cuando se alcanza un límite de trabajo.
    return resumen, errores, cursor


# Recibe el trabajo, el host y las listas del origen. Modifica resumen y errores que ya le pasó
# la función que lo invocó. El * hace obligatorio llamar al parámetro final por nombre, por
# ejemplo masiva=True.
def registrar_pagina(trabajo, host, colecciones, es_acadesys, resumen, errores, *, masiva):
    # Recorta el host a 120 caracteres para ajustarlo a la columna origen de la solicitud.
    origen = host[:120]
    # Recorre cada colección, por ejemplo clientes o proveedores. Aquí nombre es el nombre de la
    # colección.
    for nombre, filas in colecciones.items():
        # Recupera los conteos del grupo o los inicia en cero si es la primera página.
        conteo = resumen.setdefault(nombre, {'recibidos': 0, 'nuevos': 0, 'repetidos': 0,
                                            # Inicializa también los contadores de cambios, filas inválidas y duplicados idénticos de la
                                            # respuesta.
                                            'cambios': 0, 'invalidos': 0, 'duplicados_respuesta': 0})
        # Calcula el número inicial de fila usando el total recibido antes de esta página. Así la
        # numeración continúa de una página a la siguiente.
        inicio = conteo['recibidos'] + 1
        # Suma al total todas las filas recibidas, incluso las que después se rechazarán.
        conteo['recibidos'] += len(filas)
        # vistos guarda las representaciones de las filas aceptadas de esta colección en la página
        # actual. El conjunto vuelve a crearse al procesar otra página.
        vistos = set()
        # pendientes reúne los datos que luego se insertarán en bloque.
        pendientes = []
        # Recorre las filas una por una y obtiene su posición y su contenido.
        for indice, fila in enumerate(filas, inicio):
            # El try permite rechazar una fila problemática y seguir procesando las demás.
            try:
                # Decide si debe usar el adaptador específico de AcadeSys.
                if es_acadesys:
                    # Extrae los datos adaptados, el ID externo y la versión del alumno.
                    cliente, identidad, version = acadesys.mapear(fila)
                    # clientes.validar revisa el registro base. Comprueba el nombre, tipos y longitudes, y el
                    # formato del documento si existe. En esta fase puede aceptar la ausencia de documento.
                    datos = clientes.validar(cliente)
                    # Adjunta los datos de trazabilidad de AcadeSys dentro de la solicitud.
                    datos['acadesys'] = {'idCliente': identidad, 'version': version}
                    # Comprueba si el tipo de persona se deduce del documento que llegó.
                    if not inferir_persona(datos['tipo_documento'], datos['numero_documento']):
                        # Si no se deduce, quita el valor de tipo de persona por defecto. La fila queda sin
                        # clasificación automática.
                        datos.pop('tipo_persona', None)
                # Abre la ruta para APIs distintas de AcadeSys.
                else:
                    # datos_visibles conserva únicamente los campos reconocidos para la colección y comprueba la
                    # forma de los datos.
                    datos = datos_visibles(nombre, fila)
                    # Si la fila genérica representa a un cliente, aplica las reglas del directorio de clientes.
                    if nombre == 'clientes':
                        # Normaliza y valida los datos base del cliente genérico.
                        datos = clientes.validar(datos)
                # Comprueba que el resultado de la adaptación contenga algún campo reconocido.
                if not datos:
                    # Si queda vacío, registra un error de fila.
                    raise BadRequest('El registro no contiene campos reconocidos.')
                # Convierte cada fila a texto JSON con los campos en el mismo orden para reconocer copias
                # exactas.
                huella = json.dumps(datos, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
                # Comprueba si esa misma representación ya fue aceptada en la página.
                if huella in vistos:
                    # Si se repite, aumenta el contador de duplicados de respuesta.
                    conteo['duplicados_respuesta'] += 1
                    # Omite ese duplicado y continúa con la siguiente fila.
                    continue
                # Crea una solicitud con un UUID, un código pensado para distinguirla de las demás.
                item = Solicitud(id=str(uuid4()), id_local=trabajo.id_local, origen=origen, tipo=nombre,
                                 # La clave combina el identificador del trabajo con el número de fila. También se guarda la
                                 # relación con la consulta que originó el registro.
                                 clave=f'consulta:{trabajo.id}:{indice}', datos=datos, consulta_id=trabajo.id)
                # Comprueba si se está usando el procesamiento masivo.
                if masiva:
                    # En modo masivo deja la fila lista para compararla después, en el lote.
                    modo, id_registro = 'POR_COMPARAR', None
                # En modo no masivo, toma la ruta de comparación individual de clientes.
                elif nombre == 'clientes':
                    # candidato_cliente evalúa si el cliente es nuevo, si hay datos que cambiar o si ya está
                    # registrado. Los guiones bajos descartan dos valores que la función que lo invocó no necesita
                    # aquí.
                    modo, id_registro, _, _ = candidato_cliente(item)
                # Abre el caso restante, correspondiente a proveedores.
                else:
                    # Extrae el RUC de datos_comerciales. Usa un diccionario vacío si esa sección no existe.
                    ruc = (datos.get('datos_comerciales') or {}).get('ruc')
                    # Con un RUC ya registrado marca el proveedor como repetido. En los demás casos lo considera
                    # nuevo para revisión.
                    modo = 'YA_REGISTRADO' if ruc and catalogo.ruc_proveedor_repetido(ruc) else 'NUEVO'
                    # Deja el enlace a un registro destino vacío en esa ruta de proveedores.
                    id_registro = None
            # Captura datos incorrectos o conflictos detectados durante esta preparación.
            except (BadRequest, Conflict) as error:
                # Aumenta el contador de filas inválidas.
                conteo['invalidos'] += 1
                # Guarda el detalle de hasta 200 errores. El contador sigue sumando todos los errores.
                if len(errores) < 200:
                    # Anota la colección, el número de fila y la razón que comunicó la validación.
                    errores.append({'tipo': nombre, 'fila': indice, 'mensaje': error.description})
                # Salta esa fila. El resto de la página continúa.
                continue
            # Añade la huella al conjunto después de que la fila superó la preparación.
            vistos.add(huella)
            # Una fila encontrada como idéntica se marca YA_REGISTRADO. Las demás entran como PENDIENTE
            # antes de resolver su destino.
            item.estado = 'YA_REGISTRADO' if modo == 'YA_REGISTRADO' else 'PENDIENTE'
            # Comprueba si se trata del caso ya registrado.
            if modo == 'YA_REGISTRADO':
                # Guarda el identificador del registro existente si esa ruta lo devolvió.
                item.id_registro = id_registro
                # Añade un mensaje que explica el resultado.
                item.mensaje = 'Ya registrado en el catalogo.'
            # Inicia una lista de eventos con el primer evento de la solicitud.
            item.eventos = [{
                # Registra qué usuario inició la consulta y la fecha de recepción en UTC.
                'usuario': trabajo.usuario, 'fecha': datetime.now(timezone.utc).isoformat(),
                # Marca la acción como consultar y guarda el estado de la fila en ese momento.
                'accion': 'consultar', 'estado': item.estado,
                # Guarda el mensaje específico cuando existe y utiliza un mensaje de recepción en los demás
                # casos.
                'mensaje': item.mensaje or 'Recibido desde la API externa.',
            # Cierra el objeto del evento y la lista.
            }]
            # Comprueba si debe preparar una inserción por bloque.
            if masiva:
                # Añade un diccionario a la lista que espera la escritura en bloque.
                pendientes.append({
                    # Incluye el identificador de solicitud, el local, el origen y el tipo.
                    'id': item.id, 'id_local': item.id_local, 'origen': item.origen, 'tipo': item.tipo,
                    # Incluye la clave, los datos y la consulta a la cual pertenece la fila.
                    'clave': item.clave, 'datos': item.datos, 'consulta_id': item.consulta_id,
                    # Incluye el estado y el primer evento de auditoría.
                    'estado': item.estado, 'eventos': item.eventos,
                # Cierra la entrada preparada para inserción.
                })
            # Abre el caso no masivo.
            else:
                # Añade el objeto a la sesión de SQLAlchemy para que se guarde en la transacción.
                db.session.add(item)
            # Empieza a traducir el modo de comparación a la clave de contador correspondiente.
            campo = {'NUEVO': 'nuevos', 'ACTUALIZAR': 'cambios', 'YA_REGISTRADO': 'repetidos',
                     # En modo masivo, POR_COMPARAR se cuenta como por_comparar hasta que el lote produzca su
                     # resultado.
                     'POR_COMPARAR': 'por_comparar'}[modo]
            # Incrementa el contador elegido. Si no se había utilizado, comienza en cero.
            conteo[campo] = conteo.get(campo, 0) + 1
        # Recorre la lista a saltos de 500 para limitar el tamaño de cada sentencia.
        for inicio_lote in range(0, len(pendientes), 500):
            # Guarda hasta 500 solicitudes en una sola orden de inserción en la base.
            db.session.execute(insert(Solicitud.__table__).values(pendientes[inicio_lote:inicio_lote + 500]))


# Define la función que intenta procesar la siguiente consulta de la cola.
def procesar_consulta():
    # Construye un SELECT de trabajos de integración y pide a SQLAlchemy el objeto de la primera
    # fila devuelta.
    trabajo = db.session.scalar(select(ConsultaIntegracion).where(
        # Admite trabajos recién puestos en cola o que esperan un reintento.
        ConsultaIntegracion.estado.in_(('EN_COLA', 'REINTENTO')),
        # Solo toma trabajos cuyo momento programado ya llegó según el reloj de PostgreSQL.
        ConsultaIntegracion.ejecutar_en <= func.now(),
    # Ordena por fecha programada y después por ID para desempatar. Limita la selección a un
    # trabajo.
    ).order_by(ConsultaIntegracion.ejecutar_en, ConsultaIntegracion.id).limit(1)
      # Bloquea la fila elegida y salta las ya tomadas por otro worker (proceso de fondo).
      .with_for_update(skip_locked=True))
    # Comprueba si encontró un trabajo disponible.
    if trabajo is None:
        # Si no encuentra ninguno, termina la transacción abierta por la consulta.
        db.session.rollback()
        # Devuelve False para que el proceso que llama pueda esperar antes de volver a revisar la cola.
        return False
    # El resumen interno distingue la lectura masiva y conserva el avance entre ejecuciones.
    masiva = (trabajo.resumen or {}).get('todas_paginas') is True
    avance = (trabajo.resumen or {}).get('_avance', {})
    if masiva and avance.get('listo_aplicar'):
        trabajo.resumen = {**(resumen_consulta_visible(trabajo) or {}), '_avance': {'paginas': avance['paginas']}}
        return finalizar_consulta(trabajo, masiva=True)
    # Cuenta un intento de lectura. Los ajustes de tamaño de esa página ocurren dentro del intento.
    trabajo.intentos += 1
    # Abre el bloque que gestiona los errores de la consulta externa y de la preparación.
    try:
        # Si falla la página actual, el punto de guardado protege el trabajo de páginas anteriores.
        with db.session.begin_nested():
            # Guarda los conteos, los errores por fila y el cursor, que indica desde dónde seguir leyendo.
            resumen, errores, cursor = ejecutar_consulta(trabajo, por_pagina=masiva)
    # Captura las excepciones HTTP que el módulo expone para estos fallos.
    except HTTPException as error:
        # Registra el código comunicado por la excepción.
        trabajo.codigo = error.code
        # Guarda la descripción que podrá mostrarse en el historial.
        trabajo.mensaje = error.description
        # Autoriza reintento si el fallo es temporal o un timeout y todavía no se alcanzó el máximo de
        # intentos.
        fallos = avance.get('fallos', 0) + 1 if masiva else trabajo.intentos
        if masiva:
            trabajo.resumen = {**trabajo.resumen, '_avance': {**avance, 'fallos': fallos}}
        if isinstance(error, (external.FalloTemporal, external.GatewayTimeout)) and fallos < current_app.config['INTEGRACIONES_CONSULTA_INTENTOS']:
            # Cambia el trabajo a REINTENTO.
            trabajo.estado = 'REINTENTO'
            # Multiplica la espera inicial por los fallos consecutivos de la página.
            demora = current_app.config['INTEGRACIONES_REINTENTO_SEGUNDOS'] * fallos
            # Calcula la próxima fecha programada en UTC.
            trabajo.ejecutar_en = datetime.now(timezone.utc) + timedelta(seconds=demora)
        # Entra en el caso de fallo definitivo o de intentos agotados.
        else:
            # Marca la consulta como FALLIDA.
            trabajo.estado = 'FALLIDA'
            # Elimina su programación.
            trabajo.ejecutar_en = None
            # Si existe un cursor confirmado, la consulta puede reanudarse desde ese punto.
            if not (masiva and trabajo.cursor):
                trabajo.url = None
                trabajo.clave_cifrada = None
    # El else se ejecuta si la etapa de consulta y preparación terminó sin lanzar una excepción.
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
            # Confirma la página y su cursor antes de seguir o aplicar el lote.
            db.session.commit()
            return True
        return finalizar_consulta(trabajo, masiva=False)
    # Confirma en la base los cambios que terminaron correctamente.
    db.session.commit()
    # Devuelve True porque sí tomó un trabajo. El trabajo puede haber terminado, fallado o quedado
    # programado para reintento.
    return True


# Termina un trabajo cuya lectura ya está guardada y aplica sus clientes si corresponde.
def finalizar_consulta(trabajo, *, masiva):
    # La lectura ya terminó. El lote automático usa las páginas guardadas.
    # Marca la consulta como respondida, guarda el código 200 y limpia un aviso anterior.
    trabajo.estado, trabajo.codigo, trabajo.mensaje = 'RESPONDIO', 200, None
    # Quita la próxima hora de ejecución porque ya terminó la lectura.
    trabajo.ejecutar_en = None
    # Aplica el lote automáticamente si la consulta es masiva y contiene clientes.
    if masiva and 'clientes' in trabajo.resumen:
        # Prepara el manejo de fallos al aplicar el lote.
        try:
            # Si falla el MERGE, este punto de guardado permite volver a intentar solo la aplicación.
            # Abre un punto de guardado para poder revertir el MERGE si falla.
            with db.session.begin_nested():
                # Valida los clientes guardados y llama a PostgreSQL para insertar o actualizar los elegibles.
                aplicada = lotes.aplicar(trabajo.id, trabajo.id_local, trabajo.usuario)
            # Prepara un resumen nuevo, conservando las demás colecciones del trabajo.
            trabajo.resumen = {**trabajo.resumen, 'clientes': {
                # Añade cuántos clientes se agregaron, actualizaron, ya existían o se omitieron.
                **trabajo.resumen['clientes'], 'aplicacion': aplicada,
            # Cierra el resumen que se guardará para Historial.
            }}
        # Captura los errores de base de datos producidos al aplicar el lote.
        except SQLAlchemyError as error:
            # Anota en el log la clase del error para diagnóstico, sin imprimir los datos del cliente.
            current_app.logger.warning('Aplicación automática de integración fallida (%s).', type(error).__name__)
            # Informa que la lectura terminó, pero falló la aplicación automática al directorio.
            trabajo.mensaje = 'La consulta se recibió. No se pudo aplicar el lote automáticamente.'
            # Mantiene el resumen de lo que ya se había recibido.
            trabajo.resumen = {**trabajo.resumen, 'clientes': {
                # Activa la señal que permite reintentar la aplicación desde la interfaz.
                **trabajo.resumen['clientes'], 'aplicacion_error': True,
            # Cierra el resumen con la señal de error.
            }}
    # Comprueba si quedó una página pendiente para otro trabajo.
    if not trabajo.cursor:
        # Si no quedó cursor, elimina el enlace que se había guardado para continuar.
        trabajo.url = None
        # También elimina la clave externa guardada porque ya no se necesita.
        trabajo.clave_cifrada = None
    # Confirma el resultado del trabajo en PostgreSQL.
    db.session.commit()
    # Devuelve True para indicar que el worker procesó un trabajo.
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
