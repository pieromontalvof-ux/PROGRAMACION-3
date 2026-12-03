import os
from datetime import timedelta

from dotenv import load_dotenv

load_dotenv()


CORPORATE_EMAIL_DOMAIN = os.getenv("CORPORATE_EMAIL_DOMAIN", "barbarian.pe").strip().lower().lstrip("@") or "barbarian.pe"


def entero_positivo(nombre, predeterminado):
    try:
        valor = int(os.getenv(nombre, str(predeterminado)))
        if valor > 0:
            return valor
    except ValueError:
        pass
    raise ValueError(f'{nombre} debe ser un entero positivo.')


class Config:
    SQLALCHEMY_DATABASE_URI = os.getenv("DATABASE_URL", "").replace('postgres://', 'postgresql://', 1) or None
    ACADESYS_API_TOKEN = os.getenv("ACADESYS_API_TOKEN", "").strip()
    INTEGRACIONES_API_TOKEN = os.getenv("INTEGRACIONES_API_TOKEN", "")
    INTEGRACIONES_API_LOCAL = os.getenv("INTEGRACIONES_API_LOCAL", "").strip()
    INTEGRACIONES_API_ORIGEN = os.getenv("INTEGRACIONES_API_ORIGEN", "Sistema externo").strip()
    FACTILIZA_API_URL = os.getenv('FACTILIZA_API_URL', 'https://api.factiliza.com/v1').strip().rstrip('/')
    FACTILIZA_HTTP_TIMEOUT_SEGUNDOS = entero_positivo('FACTILIZA_HTTP_TIMEOUT_SEGUNDOS', 8)
    FACT_API_HTTP_TIMEOUT_SEGUNDOS = entero_positivo('FACT_API_HTTP_TIMEOUT_SEGUNDOS', 20)
    SALON_SESION_SEGUNDOS = entero_positivo('SALON_SESION_SEGUNDOS', 7200)
    SALON_AUTORIZACION_SEGUNDOS = entero_positivo('SALON_AUTORIZACION_SEGUNDOS', 120)
    ASISTENTE_FLUJO_SEGUNDOS = entero_positivo('ASISTENTE_FLUJO_SEGUNDOS', 7200)
    INVENTARIO_SEMANAS_HISTORICAS = entero_positivo('INVENTARIO_SEMANAS_HISTORICAS', 4)
    INVENTARIO_COBERTURA_DIAS = entero_positivo('INVENTARIO_COBERTURA_DIAS', 20)
    FACT_API_REINTENTO_BASE_SEGUNDOS = entero_positivo('FACT_API_REINTENTO_BASE_SEGUNDOS', 5)
    FACT_API_REINTENTO_MAX_SEGUNDOS = entero_positivo('FACT_API_REINTENTO_MAX_SEGUNDOS', 300)
    FACT_API_REINTENTO_ALEATORIO_SEGUNDOS = entero_positivo('FACT_API_REINTENTO_ALEATORIO_SEGUNDOS', 30)
    AUDITORIA_FILAS_PREDETERMINADAS = entero_positivo('AUDITORIA_FILAS_PREDETERMINADAS', 50)
    AUDITORIA_FILAS_MAXIMAS = entero_positivo('AUDITORIA_FILAS_MAXIMAS', 100)
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SECRET_KEY = os.getenv("SECRET_KEY")
    JWT_SECRET_KEY = os.getenv("JWT_SECRET_KEY")
    JWT_ACCESS_TOKEN_EXPIRES = timedelta(hours=8)
    CORS_ORIGINS = [origin.strip() for origin in os.getenv('CORS_ORIGINS', '*').split(',') if origin.strip()]
