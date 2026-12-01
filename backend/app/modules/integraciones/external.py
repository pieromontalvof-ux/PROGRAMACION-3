import ipaddress
import json
import socket
import ssl
from http.client import HTTPException, HTTPSConnection
from time import monotonic
from urllib.parse import urlsplit

from flask import current_app
from werkzeug.exceptions import BadGateway, BadRequest, GatewayTimeout

class FalloTemporal(BadGateway):
    pass


class RespuestaDemasiadoGrande(BadGateway):
    pass


def url_https(url):
    try:
        destino = urlsplit(url)
        host = destino.hostname
        if (destino.scheme != 'https' or not host or destino.port not in (None, 443)
                or destino.username is not None or destino.password is not None or destino.fragment
                or any(ord(caracter) < 33 for caracter in url)):
            raise ValueError()
        host = host.encode('idna').decode('ascii')
        if len(host) > 253:
            raise ValueError()
    except (UnicodeError, ValueError):
        raise BadRequest('Ingresa una URL HTTPS publica, sin usuario, clave ni fragmento.') from None
    return destino, host


def destino_publico(url):
    destino, host = url_https(url)
    try:
        direcciones = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError:
        raise FalloTemporal('No se pudo encontrar el servidor de la API externa.') from None
    for _, _, _, _, direccion in direcciones:
        ip = ipaddress.ip_address(direccion[0])
        if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_link_local:
            raise BadRequest('La API externa debe usar una direccion publica.')
    if not direcciones:
        raise FalloTemporal('El servidor no tiene una direccion disponible.')
    return destino, host, direcciones[0]


class ConexionVerificada(HTTPSConnection):
    def __init__(self, host, direccion):
        super().__init__(host, timeout=current_app.config['INTEGRACIONES_HTTP_TIMEOUT_SEGUNDOS'], context=ssl.create_default_context())
        self.direccion = direccion

    def connect(self):
        familia, tipo, protocolo, _, direccion = self.direccion
        canal = socket.socket(familia, tipo, protocolo)
        try:
            canal.settimeout(self.timeout)
            canal.connect(direccion)
            self.sock = self._context.wrap_socket(canal, server_hostname=self.host)
        except Exception:
            canal.close()
            raise


# Recibe el enlace de la API externa y la clave de acceso.
def consultar(url, token):
    # Separa el enlace y verifica que el servidor tenga una dirección pública y use HTTPS.
    destino, host, direccion = destino_publico(url)
    # Toma la ruta dentro del servidor. Si viene vacía, usa la raíz (/).
    ruta = destino.path or '/'
    # Comprueba si hay opciones después del signo ?, como el límite o el cursor de página.
    if destino.query:
        # Conserva esas opciones al armar la ruta que se va a consultar.
        ruta += '?' + destino.query
    # Pide una respuesta en JSON, un formato de texto que organiza los datos en campos y listas.
    cabeceras = {'Accept': 'application/json'}
    # Comprueba si se recibió una clave de acceso.
    if token:
        # Envía la clave en Authorization. Bearer indica que la clave va en esa cabecera y no en el
        # enlace.
        cabeceras['Authorization'] = 'Bearer ' + token
    # Lee el tamaño máximo permitido para una respuesta. El valor predeterminado es 4 MiB.
    limite_bytes = current_app.config['INTEGRACIONES_HTTP_MAX_BYTES']
    # Calcula hasta cuándo puede seguir leyendo. monotonic mide el tiempo sin depender de la hora
    # del sistema.
    with_deadline = monotonic() + current_app.config['INTEGRACIONES_HTTP_PLAZO_SEGUNDOS']
    # Prepara una conexión HTTPS a la dirección verificada. HTTPS cifra la comunicación con el
    # servidor.
    conexion = ConexionVerificada(host, direccion)
    # Empieza el bloque donde se atienden los fallos de la consulta.
    try:
        # Envía un GET, la petición que se usa para leer datos, junto con las cabeceras preparadas.
        conexion.request('GET', ruta, headers=cabeceras)
        # Recibe el código HTTP y las cabeceras. El contenido de la respuesta se lee más abajo.
        respuesta = conexion.getresponse()
        # Comprueba si la clave falta, es incorrecta o el servidor niega el acceso.
        if respuesta.status in (401, 403):
            # Informa que el servicio externo rechazó la solicitud.
            raise BadGateway('La API externa rechazo el acceso. Revisa su clave.')
        # Detecta 204, que significa que la solicitud tuvo éxito y la respuesta viene sin contenido.
        if respuesta.status == 204:
            # Devuelve el servidor, la ruta y una lista vacía.
            return host, destino.path, []
        # Detecta 429, exceso de peticiones, o un código 5xx del servidor externo.
        if respuesta.status == 429 or respuesta.status >= 500:
            # Marca el problema como temporal para que el proceso de fondo pueda reintentar.
            raise FalloTemporal(f'La API externa respondio con HTTP {respuesta.status}.')
        # Comprueba si se recibió otro código distinto de 200, que indica una lectura exitosa.
        if respuesta.status != 200:
            # Informa el código recibido y orienta a usar la dirección final del recurso.
            raise BadGateway(f'La API externa respondio con HTTP {respuesta.status}. Usa la URL final del recurso.')
        # Crea un espacio donde se irán juntando los bytes recibidos.
        datos = bytearray()
        # Sigue leyendo mientras el tamaño acumulado esté dentro del máximo.
        while len(datos) <= limite_bytes:
            # Revisa si ya se acabó el tiempo disponible antes de leer otro bloque.
            if monotonic() > with_deadline:
                # Detiene la lectura y avisa que el servidor tardó demasiado.
                raise GatewayTimeout('La API externa tardo demasiado. Puedes volver a solicitar los datos.')
            # Lee hasta 65.536 bytes. Cerca del máximo, permite un byte extra para detectar un exceso.
            bloque = respuesta.read1(min(65536, limite_bytes + 1 - len(datos)))
            # Comprueba si el servidor ya no envió más bytes.
            if not bloque:
                # Sale del bucle cuando termina la respuesta.
                break
            # Añade los bytes recién leídos a los que ya estaban guardados.
            datos.extend(bloque)
        # Comprueba el tamaño final de la respuesta.
        if len(datos) > limite_bytes:
            # Rechaza la respuesta demasiado grande y pide una página más pequeña.
            raise RespuestaDemasiadoGrande('La respuesta es demasiado grande. Solicita una pagina mas pequena.')
        # Separa los errores de lectura del JSON de los errores de conexión.
        try:
            # Convierte el JSON a datos de Python y devuelve el servidor, la ruta y esos datos.
            return host, destino.path, json.loads(datos)
        # Captura un JSON mal escrito o que contiene demasiados niveles de datos anidados.
        except (ValueError, RecursionError):
            # Muestra un mensaje claro sobre el JSON y omite el error interno del conversor.
            raise BadGateway('La API externa no devolvio JSON valido.') from None
    # Detecta cuando una operación de red agota su tiempo de espera.
    except TimeoutError:
        # Comunica ese problema como tiempo de espera agotado.
        raise GatewayTimeout('La API externa tardo demasiado. Puedes volver a solicitar los datos.') from None
    # Captura otros fallos de red, del intercambio HTTP o de lectura de texto.
    except (OSError, HTTPException, UnicodeError):
        # Marca el fallo como temporal y sugiere revisar el enlace y el certificado.
        raise FalloTemporal('No se pudo conectar con la API externa. Revisa la URL y el certificado.') from None
    # Ejecuta el siguiente paso tanto si se obtuvieron los datos como si hubo un error.
    finally:
        # Cierra la conexión para liberar los recursos de red.
        conexion.close()


# Busca la marca que indica desde dónde pedir la página siguiente.
def cursor_siguiente(respuesta):
    # Lee el bloque paginacion si la respuesta es un objeto.
    pagina = respuesta.get('paginacion') if isinstance(respuesta, dict) else None
    # Comprueba si la API dijo expresamente que quedan más datos.
    if isinstance(pagina, dict) and pagina.get('hayMas') is True:
        # Extrae siguienteCursor del bloque de paginación.
        cursor = pagina.get('siguienteCursor')
        # Exige un cursor de texto, con contenido y de hasta 1.024 caracteres.
        if not isinstance(cursor, str) or not cursor or len(cursor) > 1024:
            # Informa un error si hay más datos, pero el servidor no indicó cómo continuar.
            raise BadGateway('La API indica que hay mas resultados pero no entrego un cursor valido.')
        # Devuelve el cursor válido para usarlo en la próxima petición.
        return cursor
    # Devuelve None cuando no hay otra página que consultar.
    return None


def separar(datos, tipo=None):
    if isinstance(datos, dict):
        colecciones = {nombre: datos[nombre] for nombre in ('clientes', 'proveedores') if nombre in datos}
        lista = datos.get('data', datos.get('datos'))
    else:
        colecciones = {}
        lista = datos
    if not colecciones and isinstance(lista, list):
        if tipo:
            colecciones = {tipo: lista}
        elif not lista:
            colecciones = {'clientes': [], 'proveedores': []}
        else:
            raise BadGateway('La API devolvio una lista sin indicar el tipo. En Opciones de la consulta indica que contiene esa lista.')
    if not colecciones or any(not isinstance(filas, list) for filas in colecciones.values()):
        raise BadGateway('El JSON debe incluir una lista, datos en data o listas de clientes y proveedores.')
    limite_registros = current_app.config['INTEGRACIONES_HTTP_MAX_REGISTROS']
    if sum(map(len, colecciones.values())) > limite_registros:
        raise BadGateway(f'La respuesta supera {limite_registros} registros. Solicita una pagina mas pequena.')
    return colecciones
