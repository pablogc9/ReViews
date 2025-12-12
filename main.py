import os
from datetime import datetime
from flask import Flask, redirect, url_for, request, render_template, session
from dotenv import load_dotenv
import pymongo
from bson.objectid import ObjectId # Necesario para buscar por ID en MongoDB
from google.oauth2 import id_token
from google.auth.transport import requests as google_auth_requests
import requests 
import cloudinary
import cloudinary.uploader

# Cargar variables de entorno desde un archivo .env local
load_dotenv()

# --- CONFIGURACIÓN CLAVE (¡REEMPLAZA ESTOS VALORES!) ---
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "TU_CLIENT_ID_DE_GOOGLE")
GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "TU_CLIENT_SECRET_DE_GOOGLE")
MONGO_URI = os.environ.get("MONGO_URI", "TU_MONGO_URI_ATLAS")
BASE_URL = os.environ.get("BASE_URL", "http://localhost:5000")

# CLOUDINARY CREDENTIALS
CLOUDINARY_CLOUD_NAME = os.environ.get("CLOUDINARY_CLOUD_NAME", "TU_CLOUD_NAME")
CLOUDINARY_API_KEY = os.environ.get("CLOUDINARY_API_KEY", "TU_API_KEY")
CLOUDINARY_API_SECRET = os.environ.get("CLOUDINARY_API_SECRET", "TU_API_SECRET")

# Configurar Cloudinary
cloudinary.config(
    cloud_name=CLOUDINARY_CLOUD_NAME,
    api_key=CLOUDINARY_API_KEY,
    api_secret=CLOUDINARY_API_SECRET,
    secure=True 
)

# --- INICIALIZACIÓN DE FLASK Y MONGODB ---
app = Flask(__name__)
app.secret_key = os.urandom(24) 

# Conexión a MongoDB
client = None
try:
    client = pymongo.MongoClient(MONGO_URI)
    db = client.reviews_db 
    reviews_collection = db.reviews_collection
    print("Conexión a MongoDB exitosa.")
except Exception as e:
    print(f"Error al conectar con MongoDB: {e}")
    client = None

# --- Función de Geocoding (Nominatim - OpenStreetMap) ---
def get_coordinates_from_address(address):
    """
    Obtiene coordenadas (lat, lon) usando la API de Nominatim (OpenStreetMap).
    (Requisito: Mapas y Geocoding)
    """
    geocode_url = "https://nominatim.openstreetmap.org/search"
    
    params = {
        'q': address,
        'format': 'json',
        'limit': 1
    }
    
    # Nominatim pide un User-Agent identificativo
    headers = {
        'User-Agent': 'ReViewsApp/1.0 (reviews-user@uma.es)'
    }
    
    try:
        response = requests.get(geocode_url, params=params, headers=headers, timeout=10) 
        response.raise_for_status() 
        data = response.json()
        
        if data and len(data) > 0:
            lat = float(data[0]['lat'])
            lon = float(data[0]['lon'])
            return lat, lon
        
    except requests.exceptions.RequestException as e:
        print(f"Error HTTP/Red al hacer Geocoding: {e}")
    except Exception as e:
        print(f"Error en el procesamiento de Geocoding: {e}")
        
    return None, None 

# --- ENDPOINTS DE AUTENTICACIÓN ---

@app.route("/")
def index():
    """Muestra la página de inicio de sesión si no hay token en la sesión."""
    if 'id_token' in session:
        return redirect(url_for('show_reviews'))
    return render_template('index.html')

@app.route("/login/google")
def google_login():
    """Redirige al usuario a la página de login de Google."""
    redirect_uri = BASE_URL + url_for('google_callback')
    auth_url = (
        f"https://accounts.google.com/o/oauth2/v2/auth?"
        f"client_id={GOOGLE_CLIENT_ID}&"
        f"redirect_uri={redirect_uri}&"
        f"response_type=code&"
        f"scope=openid%20email%20profile"
    )
    return redirect(auth_url)

@app.route("/callback")
def google_callback():
    """Recibe el código de autorización y lo intercambia por el token JWT."""
    code = request.args.get('code')
    if not code:
        return "Error: No se recibió el código de autenticación.", 400

    redirect_uri = BASE_URL + url_for('google_callback')
    token_url = "https://oauth2.googleapis.com/token"
    token_data = {
        'code': code,
        'client_id': GOOGLE_CLIENT_ID,
        'client_secret': GOOGLE_CLIENT_SECRET,
        'redirect_uri': redirect_uri,
        'grant_type': 'authorization_code',
    }
    
    try:
        response = requests.post(token_url, data=token_data).json()
        id_token_jwt = response.get('id_token')
        
        if not id_token_jwt:
            return f"Error al obtener ID Token: {response.get('error_description')}", 500
        
        session['id_token'] = id_token_jwt
        return redirect(url_for('show_reviews'))

    except Exception as e:
        return f"Error en el intercambio de token: {e}", 500

@app.route("/logout")
def logout():
    """Cierra la sesión del usuario."""
    session.pop('id_token', None)
    return redirect(url_for('index'))


# --- ENDPOINTS AUTENTICADOS Y DE DATOS ---

@app.route("/reviews")
def show_reviews(message=None):
    """
    Muestra la página de reseñas, verifica el token y carga las reseñas de la DB.
    (Requisito: Visualización de reseñas)
    """
    if 'id_token' not in session:
        return redirect(url_for('index'))

    id_token_jwt = session['id_token']
    try:
        # Verifica la autenticación
        user_info = id_token.verify_oauth2_token(
            id_token_jwt, 
            google_auth_requests.Request(), 
            GOOGLE_CLIENT_ID
        )

        # 1. Leer Reseñas
        all_reviews = []
        if client:
            # Ordenar por nombre del establecimiento
            all_reviews = list(reviews_collection.find().sort('establecimiento_nombre', pymongo.ASCENDING))
        
        # Extraer datos del token
        iat_ts = datetime.fromtimestamp(user_info.get('iat'))
        exp_ts = datetime.fromtimestamp(user_info.get('exp'))

        # 2. Renderizar la página con los datos del token y las reseñas
        return render_template(
            'reviews.html',
            user_name=user_info.get('name'),
            user_email=user_info.get('email'),
            id_token=id_token_jwt,
            iat=iat_ts.strftime('%Y-%m-%d %H:%M:%S'),
            exp=exp_ts.strftime('%Y-%m-%d %H:%M:%S'),
            message=message,
            reviews=all_reviews # Pasar la lista de reseñas
        )

    except ValueError:
        session.pop('id_token', None)
        return "Autenticación fallida o token inválido.", 401
    except Exception as e:
        return f"Error de autenticación: {e}", 500


@app.route("/api/reviews", methods=['POST'])
def create_review():
    """Crea una nueva reseña. (Requisito: Creación de reseñas, Imágenes, Geocoding)"""
    
    # 0. Verificar la Autenticación
    id_token_jwt = session.get('id_token')
    if not id_token_jwt:
        return redirect(url_for('index'))

    try:
        user_info = id_token.verify_oauth2_token(
            id_token_jwt, 
            google_auth_requests.Request(), 
            GOOGLE_CLIENT_ID
        )
    except ValueError:
        return redirect(url_for('index'))

    # 1. Obtener datos del formulario
    name = request.form.get('name')
    address = request.form.get('address')
    rating = request.form.get('rating')
    uploaded_files = request.files.getlist('images') 
    
    try:
        rating = int(rating)
    except (ValueError, TypeError):
        return redirect(url_for('show_reviews', message='Error: La valoración debe ser un número entre 0 y 5.'))
    
    if not all([name, address, rating is not None]):
        return redirect(url_for('show_reviews', message='Error: Faltan campos obligatorios.'))
    
    # 2. Geocoding: Obtener Coordenadas
    lat, lon = get_coordinates_from_address(address)
    
    if lat is None or lon is None:
        return redirect(url_for('show_reviews', message='Error: No se pudo obtener la coordenada GPS de la dirección.'))

    # 3. Subida de Imágenes a Cloudinary
    image_uris = []
    if uploaded_files:
        try:
            for file in uploaded_files:
                 if file.filename:
                     # Usamos uploader.upload para subir la imagen a Cloudinary
                     upload_result = cloudinary.uploader.upload(file)
                     
                     secure_url = upload_result.get('secure_url')
                     if secure_url:
                         image_uris.append(secure_url)
                         
        except Exception as e:
            print(f"Error al subir imagen a Cloudinary: {e}")
            return redirect(url_for('show_reviews', message='Error: Falló la subida de imágenes al servidor cloud.'))

    # 4. Preparar y Guardar en MongoDB
    review_data = {
        "establecimiento_nombre": name,
        "establecimiento_direccion": address,
        "coordenadas_lat": lat,
        "coordenadas_lon": lon,
        "valoracion": rating,
        
        "token_oauth": id_token_jwt,
        "autor_email": user_info.get('email'),
        "autor_nombre": user_info.get('name'),
        "token_emision_ts": datetime.fromtimestamp(user_info.get('iat')),
        "token_caducidad_ts": datetime.fromtimestamp(user_info.get('exp')),
        "imagen_uris": image_uris
    }
    
    if client:
        reviews_collection.insert_one(review_data)
        message_to_user = f'Reseña de "{name}" creada con éxito.'
    else:
        message_to_user = 'Error: No se pudo conectar a MongoDB. Reseña no guardada.'
        
    return redirect(url_for('show_reviews', message=message_to_user))


@app.route("/reviews/detail/<review_id>")
def view_review_detail(review_id):
    """
    Muestra la información detallada de una reseña específica.
    (Requisito: Visualización detallada)
    """
    if 'id_token' not in session:
        return redirect(url_for('index'))
    
    # 1. Obtener la reseña por ID
    review = None
    if client:
        try:
            review = reviews_collection.find_one({"_id": ObjectId(review_id)})
        except:
            pass 
            
    if not review:
        return "Error 404: Reseña no encontrada.", 404
        
    # 2. Renderizar la plantilla de detalle
    return render_template('review_detail.html', review=review)


@app.route("/api/geocode")
def geocode_search():
    """
    Endpoint de API para la búsqueda de geocoding en el frontend (para centrar el mapa).
    (Requisito: Mapas y Geocoding - Búsqueda en el mapa)
    """
    address = request.args.get('address')
    if not address:
        return {"error": "Falta la dirección."}, 400
        
    lat, lon = get_coordinates_from_address(address)
    
    if lat is None or lon is None:
        return {"error": "Coordenadas no encontradas."}, 404
        
    # Devolver las coordenadas como JSON al JavaScript del frontend
    return {"lat": lat, "lon": lon}


if __name__ == "__main__":
    if client is None and MONGO_URI != "TU_MONGO_URI_ATLAS":
        print("¡ADVERTENCIA: La aplicación correrá localmente, pero la conexión a la base de datos ha fallado!")
    
    app.run(debug=True, port=5000)