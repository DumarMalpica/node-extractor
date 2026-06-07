import sys
import subprocess
import os

REQUIRED_PACKAGES = [
    "fastapi",
    "uvicorn",
    "pydantic",
    "python-multipart",
    "neo4j",
    "anthropic",
    "python-dotenv",
    "pdfplumber",
    "pypdf",
    "Pillow",
    "chromadb",
    "sentence-transformers",
]

def check_and_install_dependencies():
    print("=== DocGraph AI Server Bootstrapper ===")
    print("Verificando dependencias necesarias...")
    
    missing_packages = []
    for pkg in REQUIRED_PACKAGES:
        # Translate pkg names for import checking
        import_name = pkg.replace("-", "_")
        if pkg == "Pillow":
            import_name = "PIL"
            
        try:
            __import__(import_name)
        except ImportError:
            missing_packages.append(pkg)
            
    if missing_packages:
        print(f"Paquetes faltantes encontrados: {missing_packages}")
        print("Instalando dependencias mediante pip...")
        try:
            subprocess.check_call([sys.executable, "-m", "pip", "install", *missing_packages])
            print("¡Todas las dependencias se instalaron correctamente!")
        except Exception as e:
            print(f"Error al instalar dependencias: {e}")
            print("Por favor, instala los paquetes manualmente ejecutando: pip install -r requirements.txt")
            sys.exit(1)
    else:
        print("[OK] Todas las dependencias de Python están al día.")

def verify_env_file():
    env_path = os.path.join(os.path.dirname(__file__), ".env")
    if not os.path.exists(env_path):
        print("[Alerta] El archivo .env no existe. Creando uno básico...")
        with open(env_path, "w", encoding="utf-8") as f:
            f.write("ANTHROPIC_API_KEY=tu_key_aqui\n\n# Neo4j\nNEO4J_URI=bolt://localhost:7687\nNEO4J_USER=neo4j\nNEO4J_PASSWORD=tu_password_aqui\n")
        print("¡Archivo .env creado! Recuerda configurar tu ANTHROPIC_API_KEY en él.")
    else:
        print("[OK] Archivo .env verificado.")

def start_server():
    print("\nIniciando servidor FastAPI en http://127.0.0.1:8000...")
    print("Presiona Ctrl+C para detener el servidor.\n")
    try:
        import uvicorn
        uvicorn.run("app:app", host="127.0.0.1", port=8000, reload=True)
    except KeyboardInterrupt:
        print("\nServidor detenido.")
    except Exception as e:
        print(f"Error al iniciar el servidor: {e}")

if __name__ == "__main__":
    check_and_install_dependencies()
    verify_env_file()
    start_server()
