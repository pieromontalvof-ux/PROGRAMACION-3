import re
from urllib.parse import parse_qsl, urlencode, urlsplit

from werkzeug.exceptions import BadGateway, BadRequest

from .external import cursor_siguiente


def corresponde(ruta):
    return ruta.rstrip('/') in (
        '/api/integracion/v1/clientes', '/api/integracion/v1/clientes/pendientes',
    )


# Construye otro enlace para pedir menos clientes por página.
def reducir_pagina(url):
    # Separa el enlace en servidor, ruta y opciones.
    partes = urlsplit(url)
    # Lee las opciones del enlace, incluso si alguna tiene valor vacío.
    parametros = parse_qsl(partes.query, keep_blank_values=True)
    # Busca todos los valores enviados para la opción limite.
    limites = [valor for nombre, valor in parametros if nombre == 'limite']
    # Comprueba si el enlace tiene más de un límite y por eso es ambiguo.
    if len(limites) > 1:
        # Si hay varios límites, devuelve None. Eso indica que no se puede reducir.
        return None
    # Intenta convertir el límite a un número.
    try:
        # Usa el límite enviado o el valor predeterminado de AcadeSys, que es 50.
        limite = int(limites[0]) if limites else 50
    # Captura el caso de un límite que no se puede convertir a entero.
    except ValueError:
        # Devuelve None para que el trabajador trate el fallo sin adivinar otro valor.
        return None
    # Solo permite reducir un límite entre 2 y 100. Con 1 ya se pide un solo cliente.
    if not 1 < limite <= 100:
        # Devuelve None si el valor está fuera del rango que se puede reducir.
        return None
    # Quita el límite anterior y conserva el resto de las opciones, incluido el cursor.
    restantes = [(nombre, valor) for nombre, valor in parametros if nombre != 'limite']
    # Agrega la mitad del límite redondeada hacia abajo. Por ejemplo, 50 se convierte en 25.
    return partes._replace(query=urlencode([*restantes, ('limite', limite // 2)])).geturl()


# Lee una página que AcadeSys ya respondió en JSON.
def leer(respuesta):
    # Reconoce la lista vacía que puede devolver la lectura cuando la API responde sin contenido.
    if isinstance(respuesta, list) and not respuesta:
        # Devuelve cero clientes y un cursor vacío porque no hay otra página en esa respuesta.
        return {'clientes': []}, None
    # Comprueba que la respuesta sea un objeto y que su propiedad datos sea una lista.
    if not isinstance(respuesta, dict) or not isinstance(respuesta.get('datos'), list):
        # Rechaza una respuesta que no tiene la estructura esperada de AcadeSys.
        raise BadGateway('La respuesta de AcadeSys no incluye la lista datos.')
    # Comprueba que la página no exceda los 100 alumnos que admite el adaptador.
    if len(respuesta['datos']) > 100:
        # Comunica el error si el origen devolvió más de 100 alumnos en esa página.
        raise BadGateway('AcadeSys devolvio mas de 100 alumnos en una pagina.')
    # Devuelve la lista con el nombre clientes y el cursor de la próxima página.
    return {'clientes': respuesta['datos']}, cursor_siguiente(respuesta)


# def mapear(fila) recibe los datos de un alumno tal como llegaron desde AcadeSys.
def mapear(fila):
    # isinstance(fila, dict) verifica que la entrada pueda leerse como un objeto con campos.
    if not isinstance(fila, dict):
        # Si recibe, por ejemplo, una lista o un número, rechaza esa fila con BadRequest.
        raise BadRequest('El alumno debe ser un objeto JSON.')
    # Lee idCliente, el número o código que usa AcadeSys para identificar a este alumno.
    identidad = fila.get('idCliente')
    # Obtiene version, un valor que el origen proporciona con la fila.
    version = fila.get('version')
    # Exige que el identificador sea texto y que, después de recortar espacios exteriores, tenga
    # entre 1 y 120 caracteres.
    if not isinstance(identidad, str) or not 1 <= len(identidad.strip()) <= 120:
        # Si la condición falla, la fila se registra como inválida durante la preparación.
        raise BadRequest('Falta el identificador idCliente de AcadeSys.')
    # Comprueba que la versión sea texto de 64 caracteres y use solo números y las letras de A a F.
    if not isinstance(version, str) or not re.fullmatch(r'[0-9a-fA-F]{64}', version):
        # Si la versión falta o es incorrecta, rechaza el registro.
        raise BadRequest('Falta la version valida del alumno en AcadeSys.')
    # Prepara nombre y apellidos por separado, para poder unirlos si falta el nombre completo.
    partes = (fila.get(campo) for campo in ('nombres', 'apellidoPaterno', 'apellidoMaterno'))
    # Usa nombreCompleto cuando tiene un valor utilizable según la condición de Python. Si está
    # vacío o ausente, une las partes que sean texto y contengan algo después de recortarlas.
    nombre = fila.get('nombreCompleto') or ' '.join(p.strip() for p in partes if isinstance(p, str) and p.strip())
    # Abre el diccionario con los nombres de campo que espera Barbarito.
    cliente = {
        # Guarda el resultado del paso anterior en nombre.
        'nombre': nombre,
        # Traduce tipoDocumento y numeroDocumento a tipo_documento y numero_documento. Si falta alguno,
        # .get() devuelve None.
        'tipo_documento': fila.get('tipoDocumento'), 'numero_documento': fila.get('numeroDocumento'),
        # Traduce correo a email y celular a telefono.
        'email': fila.get('correo'), 'telefono': fila.get('celular'),
    # Cierra el diccionario. En este adaptador la dirección no forma parte de los campos mapeados.
    }
    # Devuelve el cliente adaptado, el ID externo sin espacios y la versión en minúsculas.
    return cliente, identidad.strip(), version.lower()
