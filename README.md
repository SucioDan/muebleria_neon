# Sistema Mueblería - Cloud Neon

## 1. Crear y activar entorno virtual
```bash
python -m venv venv
.\venv\Scripts\activate
pip install -r requirements.txt
```

## 2. Configurar Neon
Edita el archivo `app/.env` y pega tu `DATABASE_URL` de Neon.

## 3. Ejecutar el proyecto
```bash
cd app
python run.py
```

Abre en tu navegador: http://127.0.0.1:8000

### Usuarios de prueba (se crean automáticamente al iniciar)
- **Admin:** `admin@muebleria.com` / `admin123`
- **Almacén:** `almacen@muebleria.com` / `almacen123`
- **Vendedor:** `vendedor@muebleria.com` / `vendedor123`
