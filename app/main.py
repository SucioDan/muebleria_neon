
import os
import hmac
import hashlib
import secrets
import smtplib
from email.mime.text import MIMEText
from datetime import datetime, timedelta, timezone
from contextlib import asynccontextmanager
from typing import Optional, List

from fastapi import FastAPI, HTTPException, status, Depends, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
import psycopg2
from psycopg2.extras import RealDictCursor
from psycopg2.pool import ThreadedConnectionPool
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))

DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
    raise RuntimeError("Falta DATABASE_URL en el archivo app/.env")

pool: Optional[ThreadedConnectionPool] = None
SESSIONS: dict[str, dict] = {}


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000)
    return f"{salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        salt, key = stored_hash.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000)
        return hmac.compare_digest(dk.hex(), key)
    except ValueError:
        return False


def enviar_correo_codigo(destinatario: str, codigo: str) -> bool:
    host = os.getenv("SMTP_HOST")
    port = int(os.getenv("SMTP_PORT", "587"))
    user = os.getenv("SMTP_USER")
    pwd = os.getenv("SMTP_PASS")
    if not (host and user and pwd):
        return False
    msg = MIMEText(
        f"Tu código de recuperación para la Mueblería es: {codigo}\n"
        f"Válido por 15 minutos."
    )
    msg["Subject"] = "Recuperación de contraseña - Mueblería"
    msg["From"] = user
    msg["To"] = destinatario
    try:
        with smtplib.SMTP(host, port) as server:
            server.starttls()
            server.login(user, pwd)
            server.send_message(msg)
        return True
    except Exception:
        return False


def get_conn():
    if pool is None:
        raise HTTPException(status_code=500, detail="Pool de BD no inicializado")
    return pool.getconn()


def release_conn(conn):
    if pool and conn:
        pool.putconn(conn)


def registrar_movimiento(cur, producto_id, producto_nombre, tipo, cantidad, stock_anterior, stock_nuevo, motivo, usuario_nombre):
    cur.execute(
        """
        INSERT INTO movimientos_inventario
            (producto_id, producto_nombre, tipo, cantidad, stock_anterior, stock_nuevo, motivo, usuario_nombre)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s);
        """,
        (producto_id, producto_nombre, tipo, cantidad, stock_anterior, stock_nuevo, motivo, usuario_nombre),
    )


def init_db():
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS usuarios (
                    id SERIAL PRIMARY KEY,
                    nombre VARCHAR(100) NOT NULL,
                    email VARCHAR(120) UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    rol VARCHAR(20) NOT NULL CHECK (rol IN ('admin', 'almacen', 'vendedor')),
                    creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS productos (
                    id SERIAL PRIMARY KEY,
                    sku VARCHAR(40) UNIQUE NOT NULL,
                    nombre VARCHAR(120) NOT NULL,
                    categoria VARCHAR(60) NOT NULL,
                    descripcion TEXT DEFAULT '',
                    precio NUMERIC(10, 2) NOT NULL CHECK (precio >= 0),
                    stock INTEGER NOT NULL DEFAULT 0 CHECK (stock >= 0),
                    creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS ventas (
                    id SERIAL PRIMARY KEY,
                    vendedor_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
                    cliente VARCHAR(120) DEFAULT 'Público General',
                    total NUMERIC(12, 2) NOT NULL,
                    fecha TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS detalle_ventas (
                    id SERIAL PRIMARY KEY,
                    venta_id INTEGER REFERENCES ventas(id) ON DELETE CASCADE,
                    producto_id INTEGER REFERENCES productos(id) ON DELETE SET NULL,
                    producto_nombre VARCHAR(120) NOT NULL,
                    cantidad INTEGER NOT NULL,
                    precio_unitario NUMERIC(10, 2) NOT NULL,
                    subtotal NUMERIC(12, 2) NOT NULL
                );

                CREATE TABLE IF NOT EXISTS codigos_recuperacion (
                    id SERIAL PRIMARY KEY,
                    email VARCHAR(120) NOT NULL,
                    codigo VARCHAR(10) NOT NULL,
                    expira_en TIMESTAMP WITH TIME ZONE NOT NULL,
                    usado BOOLEAN DEFAULT FALSE
                );

                CREATE TABLE IF NOT EXISTS movimientos_inventario (
                    id SERIAL PRIMARY KEY,
                    producto_id INTEGER REFERENCES productos(id) ON DELETE SET NULL,
                    producto_nombre VARCHAR(120) NOT NULL,
                    tipo VARCHAR(20) NOT NULL CHECK (tipo IN ('entrada', 'salida')),
                    cantidad INTEGER NOT NULL CHECK (cantidad > 0),
                    stock_anterior INTEGER NOT NULL,
                    stock_nuevo INTEGER NOT NULL,
                    motivo VARCHAR(150) NOT NULL,
                    usuario_nombre VARCHAR(100) NOT NULL,
                    fecha TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)

            cur.execute("SELECT COUNT(*) FROM usuarios;")
            if cur.fetchone()[0] == 0:
                usuarios_base = [
                    ("Administrador", "admin@muebleria.com", hash_password("admin123"), "admin"),
                    ("Encargado Almacén", "almacen@muebleria.com", hash_password("almacen123"), "almacen"),
                    ("Vendedor Principal", "vendedor@muebleria.com", hash_password("vendedor123"), "vendedor"),
                ]
                cur.executemany(
                    "INSERT INTO usuarios (nombre, email, password_hash, rol) VALUES (%s, %s, %s, %s);",
                    usuarios_base,
                )

            cur.execute("SELECT COUNT(*) FROM productos;")
            if cur.fetchone()[0] == 0:
                muebles_base = [
                    ("SALA-001", "Sofá Modular Gris 3 Plazas", "Salas", "Tapizado en lino resistente, estructura de pino", 12500.00, 8),
                    ("COM-001", "Comedor Parota 6 Sillas", "Comedores", "Mesa de madera sólida con 6 sillas acojinadas", 18900.00, 4),
                    ("REC-001", "Base de Cama Queen Minimalista", "Recámaras", "Madera de encino con cabecera integrada", 7400.00, 12),
                    ("OFI-001", "Escritorio Ejecutivo en L", "Oficina", "Cubierta melamina nogal con estructura metálica", 4850.00, 15),
                    ("DEC-001", "Mesa de Centro Nórdica", "Salas", "Patas de madera natural y cubierta blanca", 2300.00, 3),
                ]
                cur.executemany(
                    "INSERT INTO productos (sku, nombre, categoria, descripcion, precio, stock) VALUES (%s, %s, %s, %s, %s, %s);",
                    muebles_base,
                )
        conn.commit()
    finally:
        release_conn(conn)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global pool
    pool = ThreadedConnectionPool(minconn=1, maxconn=10, dsn=DATABASE_URL)
    init_db()
    yield
    if pool:
        pool.closeall()


app = FastAPI(title="Sistema Mueblería - Cloud Neon", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

static_dir = os.path.join(os.path.dirname(__file__), "static")
app.mount("/static", StaticFiles(directory=static_dir), name="static")


# --- Modelos Pydantic ---
class LoginRequest(BaseModel):
    email: str
    password: str


class SolicitarRecuperacion(BaseModel):
    email: str


class ConfirmarRecuperacion(BaseModel):
    email: str
    codigo: str
    nueva_password: str = Field(min_length=6)


class UsuarioCreate(BaseModel):
    nombre: str
    email: str
    password: str = Field(min_length=6)
    rol: str


class UsuarioUpdateRol(BaseModel):
    rol: str


class ProductoCreate(BaseModel):
    sku: str
    nombre: str
    categoria: str
    descripcion: str = ""
    precio: float = Field(ge=0)
    stock: int = Field(ge=0)


class ProductoUpdate(BaseModel):
    sku: Optional[str] = None
    nombre: Optional[str] = None
    categoria: Optional[str] = None
    descripcion: Optional[str] = None
    precio: Optional[float] = Field(default=None, ge=0)
    stock: Optional[int] = Field(default=None, ge=0)


class MovimientoCreate(BaseModel):
    producto_id: int
    tipo: str  # entrada | salida
    cantidad: int = Field(gt=0)
    motivo: str = "Movimiento manual de almacén"


class ItemCarrito(BaseModel):
    producto_id: int
    cantidad: int = Field(gt=0)


class VentaCreate(BaseModel):
    cliente: str = "Público General"
    items: List[ItemCarrito]


# --- Dependencias de autenticación y roles ---
def get_current_user(authorization: Optional[str] = Header(default=None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="No autenticado")
    token = authorization.split(" ", 1)[1]
    user = SESSIONS.get(token)
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Sesión expirada o inválida")
    return user


def require_roles(*roles):
    def checker(user: dict = Depends(get_current_user)):
        if user["rol"] not in roles:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No tienes permisos para esta acción")
        return user
    return checker


@app.get("/")
def root():
    return RedirectResponse(url="/static/index.html")


# --- Auth y recuperación ---
@app.post("/api/login")
def login(data: LoginRequest):
    conn = get_conn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM usuarios WHERE LOWER(email) = LOWER(%s);", (data.email.strip(),))
            user = cur.fetchone()
            if not user or not verify_password(data.password, user["password_hash"]):
                raise HTTPException(status_code=401, detail="Correo o contraseña incorrectos")

            token = secrets.token_urlsafe(32)
            user_info = {
                "id": user["id"],
                "nombre": user["nombre"],
                "email": user["email"],
                "rol": user["rol"],
            }
            SESSIONS[token] = user_info
            return {"token": token, "usuario": user_info}
    finally:
        release_conn(conn)


@app.post("/api/logout")
def logout(authorization: Optional[str] = Header(default=None)):
    if authorization and authorization.startswith("Bearer "):
        SESSIONS.pop(authorization.split(" ", 1)[1], None)
    return {"mensaje": "Sesión cerrada"}


@app.post("/api/recuperar/solicitar")
def solicitar_recuperacion(data: SolicitarRecuperacion):
    conn = get_conn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT id, email FROM usuarios WHERE LOWER(email) = LOWER(%s);", (data.email.strip(),))
            user = cur.fetchone()
            if not user:
                raise HTTPException(status_code=404, detail="No existe un usuario con ese correo")

            codigo = f"{secrets.randbelow(900000) + 100000}"
            expira = datetime.now(timezone.utc) + timedelta(minutes=15)
            cur.execute(
                "INSERT INTO codigos_recuperacion (email, codigo, expira_en) VALUES (%s, %s, %s);",
                (user["email"], codigo, expira),
            )
            conn.commit()

            enviado = enviar_correo_codigo(user["email"], codigo)
            if enviado:
                return {"mensaje": "Código enviado a tu correo electrónico."}
            return {
                "mensaje": "SMTP no configurado (Modo Demo). Usa este código para cambiar tu contraseña:",
                "codigo_demo": codigo,
            }
    finally:
        release_conn(conn)


@app.post("/api/recuperar/confirmar")
def confirmar_recuperacion(data: ConfirmarRecuperacion):
    conn = get_conn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT * FROM codigos_recuperacion
                WHERE LOWER(email) = LOWER(%s) AND codigo = %s AND usado = FALSE
                ORDER BY id DESC LIMIT 1;
                """,
                (data.email.strip(), data.codigo.strip()),
            )
            registro = cur.fetchone()
            if not registro:
                raise HTTPException(status_code=400, detail="Código inválido")
            if registro["expira_en"] < datetime.now(timezone.utc):
                raise HTTPException(status_code=400, detail="El código ha expirado")

            nuevo_hash = hash_password(data.nueva_password)
            cur.execute(
                "UPDATE usuarios SET password_hash = %s WHERE LOWER(email) = LOWER(%s);",
                (nuevo_hash, data.email.strip()),
            )
            cur.execute("UPDATE codigos_recuperacion SET usado = TRUE WHERE id = %s;", (registro["id"],))
            conn.commit()
            return {"mensaje": "Contraseña actualizada correctamente. Ya puedes iniciar sesión."}
    finally:
        release_conn(conn)


# --- Usuarios (Solo Admin) ---
@app.get("/api/usuarios")
def listar_usuarios(_user=Depends(require_roles("admin"))):
    conn = get_conn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT id, nombre, email, rol, creado_en FROM usuarios ORDER BY id ASC;")
            return cur.fetchall()
    finally:
        release_conn(conn)


@app.post("/api/usuarios", status_code=201)
def crear_usuario(data: UsuarioCreate, _user=Depends(require_roles("admin"))):
    if data.rol not in ("admin", "almacen", "vendedor"):
        raise HTTPException(status_code=400, detail="Rol inválido")
    conn = get_conn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                INSERT INTO usuarios (nombre, email, password_hash, rol)
                VALUES (%s, %s, %s, %s)
                RETURNING id, nombre, email, rol, creado_en;
                """,
                (data.nombre.strip(), data.email.strip().lower(), hash_password(data.password), data.rol),
            )
            nuevo = cur.fetchone()
            conn.commit()
            return nuevo
    except psycopg2.IntegrityError:
        conn.rollback()
        raise HTTPException(status_code=400, detail="Ese correo ya está registrado")
    finally:
        release_conn(conn)


@app.patch("/api/usuarios/{user_id}")
def actualizar_rol_usuario(user_id: int, data: UsuarioUpdateRol, _user=Depends(require_roles("admin"))):
    if data.rol not in ("admin", "almacen", "vendedor"):
        raise HTTPException(status_code=400, detail="Rol inválido")
    conn = get_conn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "UPDATE usuarios SET rol = %s WHERE id = %s RETURNING id, nombre, email, rol;",
                (data.rol, user_id),
            )
            actualizado = cur.fetchone()
            if not actualizado:
                raise HTTPException(status_code=404, detail="Usuario no encontrado")
            conn.commit()
            return actualizado
    finally:
        release_conn(conn)


@app.delete("/api/usuarios/{user_id}")
def eliminar_usuario(user_id: int, current_user=Depends(require_roles("admin"))):
    if current_user["id"] == user_id:
        raise HTTPException(status_code=400, detail="No puedes eliminar tu propio usuario")
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM usuarios WHERE id = %s RETURNING id;", (user_id,))
            if not cur.fetchone():
                raise HTTPException(status_code=404, detail="Usuario no encontrado")
            conn.commit()
            return {"mensaje": "Usuario eliminado"}
    finally:
        release_conn(conn)


# --- Inventario / Productos ---
@app.get("/api/productos")
def listar_productos(
    q: Optional[str] = None,
    categoria: Optional[str] = None,
    estado_stock: Optional[str] = None,
    _user=Depends(get_current_user),
):
    conn = get_conn()
    try:
        query = "SELECT * FROM productos WHERE 1=1"
        params = []

        if q:
            query += " AND (LOWER(nombre) LIKE %s OR LOWER(sku) LIKE %s OR LOWER(descripcion) LIKE %s)"
            like = f"%{q.strip().lower()}%"
            params.extend([like, like, like])

        if categoria and categoria != "Todas":
            query += " AND categoria = %s"
            params.append(categoria)

        if estado_stock == "disponible":
            query += " AND stock > 5"
        elif estado_stock == "bajo":
            query += " AND stock BETWEEN 1 AND 5"
        elif estado_stock == "agotado":
            query += " AND stock = 0"

        query += " ORDER BY id ASC;"

        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(query, params)
            rows = cur.fetchall()
            for r in rows:
                r["precio"] = float(r["precio"])
            return rows
    finally:
        release_conn(conn)


@app.post("/api/productos", status_code=201)
def crear_producto(data: ProductoCreate, user=Depends(require_roles("admin", "almacen"))):
    conn = get_conn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                INSERT INTO productos (sku, nombre, categoria, descripcion, precio, stock)
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING *;
                """,
                (data.sku.strip().upper(), data.nombre.strip(), data.categoria.strip(), data.descripcion.strip(), data.precio, data.stock),
            )
            prod = cur.fetchone()
            if prod["stock"] > 0:
                registrar_movimiento(
                    cur, prod["id"], prod["nombre"], "entrada",
                    prod["stock"], 0, prod["stock"], "Registro inicial de producto", user["nombre"]
                )
            prod["precio"] = float(prod["precio"])
            conn.commit()
            return prod
    except psycopg2.IntegrityError:
        conn.rollback()
        raise HTTPException(status_code=400, detail="El SKU ya existe")
    finally:
        release_conn(conn)


@app.put("/api/productos/{prod_id}")
def actualizar_producto(prod_id: int, data: ProductoUpdate, user=Depends(require_roles("admin", "almacen"))):
    campos = {k: v for k, v in data.model_dump().items() if v is not None}
    if not campos:
        raise HTTPException(status_code=400, detail="No se enviaron campos para actualizar")

    set_clause = ", ".join(f"{k} = %s" for k in campos.keys())
    values = list(campos.values()) + [prod_id]

    conn = get_conn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM productos WHERE id = %s FOR UPDATE;", (prod_id,))
            anterior = cur.fetchone()
            if not anterior:
                raise HTTPException(status_code=404, detail="Producto no encontrado")

            cur.execute(f"UPDATE productos SET {set_clause} WHERE id = %s RETURNING *;", values)
            prod = cur.fetchone()

            if "stock" in campos and prod["stock"] != anterior["stock"]:
                diff = prod["stock"] - anterior["stock"]
                tipo = "entrada" if diff > 0 else "salida"
                registrar_movimiento(
                    cur, prod["id"], prod["nombre"], tipo,
                    abs(diff), anterior["stock"], prod["stock"], "Ajuste manual de stock", user["nombre"]
                )

            prod["precio"] = float(prod["precio"])
            conn.commit()
            return prod
    except psycopg2.IntegrityError:
        conn.rollback()
        raise HTTPException(status_code=400, detail="El SKU ya está en uso")
    finally:
        release_conn(conn)


@app.delete("/api/productos/{prod_id}")
def eliminar_producto(prod_id: int, user=Depends(require_roles("admin", "almacen"))):
    conn = get_conn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT id, nombre, stock FROM productos WHERE id = %s FOR UPDATE;", (prod_id,))
            prod = cur.fetchone()
            if not prod:
                raise HTTPException(status_code=404, detail="Producto no encontrado")

            cur.execute("DELETE FROM productos WHERE id = %s;", (prod_id,))
            if prod["stock"] > 0:
                registrar_movimiento(
                    cur, None, prod["nombre"], "salida",
                    prod["stock"], prod["stock"], 0, "Producto eliminado del inventario", user["nombre"]
                )
            conn.commit()
            return {"mensaje": "Producto eliminado"}
    finally:
        release_conn(conn)


# --- Entradas y Salidas de Almacén (Kardex) ---
@app.get("/api/movimientos")
def listar_movimientos(
    q: Optional[str] = None,
    tipo: Optional[str] = None,  # todos | entrada | salida
    _user=Depends(require_roles("admin", "almacen")),
):
    conn = get_conn()
    try:
        query = "SELECT * FROM movimientos_inventario WHERE 1=1"
        params = []

        if q:
            query += " AND (LOWER(producto_nombre) LIKE %s OR LOWER(motivo) LIKE %s OR LOWER(usuario_nombre) LIKE %s)"
            like = f"%{q.strip().lower()}%"
            params.extend([like, like, like])

        if tipo in ("entrada", "salida"):
            query += " AND tipo = %s"
            params.append(tipo)

        query += " ORDER BY fecha DESC, id DESC LIMIT 100;"

        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(query, params)
            return cur.fetchall()
    finally:
        release_conn(conn)


@app.post("/api/movimientos", status_code=201)
def crear_movimiento_manual(data: MovimientoCreate, user=Depends(require_roles("admin", "almacen"))):
    if data.tipo not in ("entrada", "salida"):
        raise HTTPException(status_code=400, detail="Tipo debe ser 'entrada' o 'salida'")

    conn = get_conn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM productos WHERE id = %s FOR UPDATE;", (data.producto_id,))
            prod = cur.fetchone()
            if not prod:
                raise HTTPException(status_code=404, detail="Producto no encontrado")

            stock_ant = prod["stock"]
            if data.tipo == "salida" and stock_ant < data.cantidad:
                raise HTTPException(status_code=400, detail=f"Stock insuficiente. Disponible: {stock_ant}")

            stock_nuevo = stock_ant + data.cantidad if data.tipo == "entrada" else stock_ant - data.cantidad
            cur.execute("UPDATE productos SET stock = %s WHERE id = %s;", (stock_nuevo, prod["id"]))

            motivo = data.motivo.strip() or ("Entrada de almacén" if data.tipo == "entrada" else "Salida de almacén")
            registrar_movimiento(
                cur, prod["id"], prod["nombre"], data.tipo,
                data.cantidad, stock_ant, stock_nuevo, motivo, user["nombre"]
            )
            conn.commit()
            return {"mensaje": "Movimiento registrado correctamente", "stock_nuevo": stock_nuevo}
    except HTTPException:
        conn.rollback()
        raise
    finally:
        release_conn(conn)


# --- Ventas y Carrito ---
@app.post("/api/ventas", status_code=201)
def realizar_venta(data: VentaCreate, user=Depends(require_roles("admin", "vendedor"))):
    if not data.items:
        raise HTTPException(status_code=400, detail="El carrito está vacío")

    conn = get_conn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            total = 0.0
            detalles = []
            cliente_final = data.cliente.strip() or "Público General"

            for item in data.items:
                cur.execute("SELECT * FROM productos WHERE id = %s FOR UPDATE;", (item.producto_id,))
                prod = cur.fetchone()
                if not prod:
                    raise HTTPException(status_code=404, detail=f"Producto ID {item.producto_id} no encontrado")
                if prod["stock"] < item.cantidad:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Stock insuficiente para '{prod['nombre']}'. Disponible: {prod['stock']}",
                    )

                precio = float(prod["precio"])
                subtotal = precio * item.cantidad
                total += subtotal
                stock_ant = prod["stock"]
                stock_nuevo = stock_ant - item.cantidad
                detalles.append((prod["id"], prod["nombre"], item.cantidad, precio, subtotal, stock_ant, stock_nuevo))

                cur.execute("UPDATE productos SET stock = %s WHERE id = %s;", (stock_nuevo, prod["id"]))

            cur.execute(
                "INSERT INTO ventas (vendedor_id, cliente, total) VALUES (%s, %s, %s) RETURNING id, fecha;",
                (user["id"], cliente_final, total),
            )
            venta = cur.fetchone()

            for d in detalles:
                cur.execute(
                    """
                    INSERT INTO detalle_ventas (venta_id, producto_id, producto_nombre, cantidad, precio_unitario, subtotal)
                    VALUES (%s, %s, %s, %s, %s, %s);
                    """,
                    (venta["id"], d[0], d[1], d[2], d[3], d[4]),
                )
                registrar_movimiento(
                    cur, d[0], d[1], "salida",
                    d[2], d[5], d[6], f"Venta #{venta['id']} ({cliente_final})", user["nombre"]
                )

            conn.commit()
            return {
                "venta_id": venta["id"],
                "cliente": cliente_final,
                "total": round(total, 2),
                "fecha": venta["fecha"],
                "mensaje": "Venta realizada y stock descontado correctamente",
            }
    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        release_conn(conn)


@app.get("/api/ventas")
def historial_ventas(user=Depends(require_roles("admin", "vendedor"))):
    conn = get_conn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            base_query = """
                SELECT
                    v.id,
                    v.cliente,
                    v.total,
                    v.fecha,
                    COALESCE(u.nombre, 'Eliminado') AS vendedor,
                    COALESCE(
                        json_agg(
                            json_build_object(
                                'nombre', dv.producto_nombre,
                                'cantidad', dv.cantidad,
                                'precio_unitario', dv.precio_unitario,
                                'subtotal', dv.subtotal
                            ) ORDER BY dv.id
                        ) FILTER (WHERE dv.id IS NOT NULL),
                        '[]'
                    ) AS productos
                FROM ventas v
                LEFT JOIN usuarios u ON v.vendedor_id = u.id
                LEFT JOIN detalle_ventas dv ON dv.venta_id = v.id
            """
            if user["rol"] == "admin":
                cur.execute(base_query + " GROUP BY v.id, u.nombre ORDER BY v.fecha DESC LIMIT 50;")
            else:
                cur.execute(
                    base_query + " WHERE v.vendedor_id = %s GROUP BY v.id, u.nombre ORDER BY v.fecha DESC LIMIT 50;",
                    (user["id"],),
                )
            ventas = cur.fetchall()
            for v in ventas:
                v["total"] = float(v["total"])
            return ventas
    finally:
        release_conn(conn)