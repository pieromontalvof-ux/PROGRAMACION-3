# Formato común para consultar clientes y proveedores

Barbarito consulta un recurso HTTPS que responde a `GET` y devuelve JSON. Si el recurso requiere autenticación, el administrador indica la clave en **Integraciones → Consultar otra API** y el backend envía `Authorization: Bearer <clave>`.

## Ejemplo de respuesta

Los valores de este ejemplo son ficticios. Cada recurso puede devolver solo `clientes`, solo `proveedores` o las dos listas.

```json
{
  "clientes": [
    {
      "nombre": "Cliente de prueba",
      "tipo_documento": "DNI",
      "numero_documento": "01234567",
      "email": "cliente@example.invalid"
    }
  ],
  "proveedores": [
    {
      "nombre": "Proveedor de prueba",
      "datos_comerciales": {
        "razon_social": "Proveedor de prueba",
        "telefono": "+51 999 111 222"
      }
    }
  ],
  "paginacion": {
    "hayMas": true,
    "siguienteCursor": "pagina-2"
  }
}
```

## Campos

| Recurso | Campos para la integración |
|---|---|
| Clientes | `nombre`, `tipo_documento` y `numero_documento` son necesarios para aplicar al directorio. `tipo_persona`, `email`, `telefono` y `direccion` son opcionales. |
| Proveedores | Enviar `nombre`. En `datos_comerciales` se pueden incluir `ruc`, `razon_social`, `nombre_comercial`, `direccion`, `telefono`, `email` y `contacto`. El alta se revisa en Barbarito y requiere asignar categorías. |

Envía los documentos como cadenas de texto, aunque solo contengan dígitos. Esto conserva ceros iniciales. Para clientes, los tipos aceptados son `DNI`, `RUC`, `CE` y `PASAPORTE`. Barbarito ignora los campos adicionales del origen y valida los datos que reconoce. Los clientes incompletos o con conflictos quedan para revisión.

Si el origen entrega directamente una lista o la envuelve en `data` o `datos`, indica **Clientes** o **Proveedores** en las opciones de consulta. El formato con claves `clientes` y `proveedores` ya identifica el contenido.

## Paginación y aplicación

Si `hayMas` es `true`, devuelve un `siguienteCursor` de texto. Barbarito pide la página siguiente usando ese valor en el parámetro `cursor`. En la última página puedes indicar `hayMas: false` u omitir el bloque de paginación. Con la configuración predeterminada, cada respuesta genérica admite hasta 2.000 filas y 4 MiB.

Barbarito guarda el avance por página. Al terminar la lectura del lote, aplica los clientes elegibles mediante `MERGE` por tipo y número de documento. Los proveedores quedan en la bandeja para su revisión. El [lector genérico](../backend/app/modules/integraciones/external.py) y la [preparación de solicitudes](../backend/app/modules/integraciones/routes.py) definen el comportamiento.
