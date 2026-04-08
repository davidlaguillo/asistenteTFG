#!/opt/elias/.venv/bin/python3
"""
Sistema de Conversación con IA + Deepgram nova-3
VitalPBX AGI Script
"""

import sys
import os
import logging
import requests
import uuid
import time
from datetime import datetime
from pathlib import Path
from dotenv import load_dotenv
from deepgram import DeepgramClient

# Nuevos
from core.grafo import crear_grafo
from tts import synthesize_text
from langchain_core.messages import HumanMessage, AIMessage
from core.tools import configurar_backend_llamadas
import json

# Cargar variables de entorno
load_dotenv('/opt/elias/.env')

# ==================== CONFIGURACIÓN ====================
DEEPGRAM_API_KEY = os.getenv('DEEPGRAM_API_KEY')
N8N_WEBHOOK_URL = os.getenv('N8N_WEBHOOK_URL')

# Configuración de timeouts (ajustables)
SILENCE_TIMEOUT = 1500  # ms (1.5 segundos) - detección fin de frase
MAX_RECORDING_TIME = 7000  # ms (7 segundos) - timeout total
N8N_RESPONSE_TIMEOUT = 10  # segundos - timeout respuesta N8N
INACTIVITY_TIMEOUT = 10000  # ms (10 segundos) - timeout si no habla nada
AUDIO_SAMPLE_RATE = int(os.getenv('AUDIO_SAMPLE_RATE', '16000'))

# Configuración ARI para transferencias
ARI_HOST = os.getenv('ARI_HOST', '127.0.0.1')
ARI_PORT = os.getenv('ARI_PORT', '8088')
ARI_USER = os.getenv('ARI_USER', 'admin_ari')
ARI_PASSWORD = os.getenv('ARI_PASSWORD', 'XSye9a6jPoH@#8')
ARI_BASE_URL = f'http://{ARI_HOST}:{ARI_PORT}/ari'

# Directorios
BASE_DIR = Path("/opt/elias")
LOG_DIR = BASE_DIR / "logs"
RECORDINGS_DIR = BASE_DIR / "recordings"

# Asegurar que existen los directorios
LOG_DIR.mkdir(parents=True, exist_ok=True)
RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)

# Logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(message)s',
    handlers=[
        logging.FileHandler(LOG_DIR / "conversation.log"),
        logging.StreamHandler(sys.stderr)
    ]
)
logger = logging.getLogger('DeepgramAGI')


#temporal aqui

def limpiar_historial(messages):
    nuevo = []
    ultimo_ai = None
    for m in messages:
        if m.type in ["tool"]:
            continue
        if isinstance(m, AIMessage):
            ultimo_ai = m
            continue
        if isinstance(m, HumanMessage):
            if ultimo_ai is not None:
                nuevo.append(ultimo_ai)
                ultimo_ai = None
            nuevo.append(m)
    if ultimo_ai is not None:
        nuevo.append(ultimo_ai)
    return nuevo


# ==================== CLASE AGI ====================
class AGI:
    """Manejador AGI simplificado"""
    
    def __init__(self):
        self.env = {}
        self._read_env()
        logger.info("✅ AGI Init")
    
    def _read_env(self):
        """Lee variables de entorno de Asterisk"""
        while True:
            line = sys.stdin.readline().strip()
            if not line:
                break
            if ':' in line:
                key, val = line.split(':', 1)
                self.env[key.strip()] = val.strip()
    
    def _cmd(self, command):
        """Envía comando y recibe respuesta"""
        sys.stdout.write(command + '\n')
        sys.stdout.flush()
        return sys.stdin.readline().strip()
    
    def answer(self):
        """Contesta llamada"""
        return self._cmd('ANSWER')
    
    def stream_file(self, path):
        """Reproduce audio (sin extensión)"""
        filename = str(path).replace('.wav', '').replace('.gsm', '')
        return self._cmd(f'STREAM FILE {filename} ""')
    
    def get_channel(self):
        """Obtiene el Channel ID actual"""
        return self.env.get('agi_channel', '')
    
    def get_variable(self, variable_name):
        """Obtiene una variable de canal usando GET VARIABLE"""
        response = self._cmd(f'GET VARIABLE {variable_name}')
        # Respuesta formato: "200 result=1 (valor)" o "200 result=0"
        if 'result=1' in response and '(' in response:
            # Extraer el valor entre paréntesis
            value = response.split('(')[1].split(')')[0]
            return value
        return None
    
    def record_file(self, filename, timeout_ms=7000, silence_sec=1.5, beep=True):
        """Graba audio con logging detallado y detección de silencio"""
        # RECORD FILE: filename format escape_digits timeout offset beep silence
        beep_flag = 'BEEP' if beep else ''
        cmd = f'RECORD FILE {filename} wav "" {timeout_ms} 0 {beep_flag} s={silence_sec}'
        logger.info(f"🎙️ Comando AGI: {cmd}")
        response = self._cmd(cmd)
        logger.info(f"📝 Respuesta AGI: {response}")
        return response
    
    def exec_dial(self, destination):
        """
        Establece variables de transferencia para que el dialplan las procese.
        """
        logger.info(f"📞 Configurando transferencia a: {destination}")
        
        # Obtener el contexto actual
        current_context = self.env.get('agi_context', 'from-internal')
        logger.info(f"📋 Contexto actual: {current_context}")
        
        # Determinar el contexto destino
        if current_context.startswith('T5_'):
            dest_context = 'T5_ARS-all'
        else:
            dest_context = 'from-internal'
        
        logger.info(f"📋 Destino: {dest_context},{destination},1")
        
        # Establecer variables que el dialplan leerá
        self._cmd(f'SET VARIABLE TRANSFER_CONTEXT {dest_context}')
        self._cmd(f'SET VARIABLE TRANSFER_EXTEN {destination}')
        self._cmd(f'SET VARIABLE TRANSFER_PRIORITY 1')
        
        logger.info(f"✅ Variables de transferencia configuradas")
        logger.info(f"📋 El dialplan ejecutará: Goto({dest_context},{destination},1)")
        
        return True

# ==================== CLASE CONVERSACIÓN ====================
class ConversationHandler:
    """Maneja el flujo de conversación"""
    
    def __init__(self, agi):

        self.agente = crear_grafo()
        self.state = {
            "messages": [],
            "estado_actual": "saludo",
            "slots": {"traspaso_normal_realizado": "false", "traspaso_emergencia_realizado": "false"},
            "respuesta": None,
        }

        self.stop_requested = False

        configurar_backend_llamadas(self)

        self.agi = agi
        self.conversation_id = str(uuid.uuid4())[:8]
        self.chunk_number = 0
        
        # Capturar número llamante (prioridad: CALLERID(ANI) > agi_calleridnum > agi_callerid)
        caller_sources = [
            ('CALLERID(ANI)', agi.get_variable('CALLERID(ANI)')),
            ('agi_calleridnum', agi.env.get('agi_calleridnum')),
            ('agi_callerid', agi.env.get('agi_callerid')),
        ]
        
        # Usar la primera que tenga un valor válido (no vacío y no sea extensión interna)
        self.caller = None
        for name, value in caller_sources:
            if value and len(value) > 4 and value != '9999':
                self.caller = value
                break
        
        if not self.caller:
            self.caller = 'unknown'
        
        # Capturar número llamado (DID = número marcado originalmente)
        self.called = agi.env.get('agi_dnid') or agi.env.get('agi_extension', 'unknown')
        
        logger.info(f"🎙️ Conv: {self.conversation_id}... | {self.caller} -> {self.called}")
    
    def record_chunk(self):
        """
        Graba un chunk de audio con detección de silencio optimizada.
        
        Returns:
            Path: ruta al archivo grabado o None si falla
        """
        self.chunk_number += 1
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        # Guardar en recordings para análisis
        audio_file = Path("/opt/elias/recordings") / f"call_{self.conversation_id}_{ts}"
        
        start_time = time.time()
        logger.info(f"🎙️ Grabando... ({MAX_RECORDING_TIME/1000}s max, {SILENCE_TIMEOUT/1000}s silencio)")
        
        # En el primer turno, usar timeout más largo para dar tiempo al usuario
        # Si no habla en 10 segundos, se termina la llamada
        timeout_to_use = INACTIVITY_TIMEOUT if self.chunk_number == 1 else MAX_RECORDING_TIME
        
        # Usar RECORD FILE con timeout y silencio configurables (sin beep extra)
        response = self.agi.record_file(str(audio_file), timeout_ms=timeout_to_use, silence_sec=SILENCE_TIMEOUT/1000, beep=False)
        
        record_time = time.time() - start_time
        
        # Verificar que el archivo se creó
        audio_file = Path(f"{audio_file}.wav")
        if audio_file.exists():
            file_size = audio_file.stat().st_size
            logger.info(f"✅ Grabado: {file_size} bytes en {record_time:.2f}s")
            return audio_file
        else:
            logger.error(f"❌ No se pudo grabar el archivo: {audio_file}")
            return None
    
    def transcribe(self, audio_file):
        """
        Transcribe el audio usando Deepgram nova-3
        
        Args:
            audio_file: Path al archivo de audio
            
        Returns:
            str: texto transcrito
        """
        try:
            start_time = time.time()
            logger.info(f"🔤 Transcribiendo...")
            
            # Convertir audio a 16kHz para mejor calidad
            audio_16k = Path('/tmp') / f"{Path(audio_file).stem}_16k.wav"
            
            import subprocess
            result = subprocess.run(
                ['sox', str(audio_file), '-r', '16000', '-c', '1', '-b', '16', str(audio_16k), 'norm'],
                capture_output=True,
                text=True
            )
            
            if result.returncode != 0:
                logger.error(f"❌ Error sox: {result.stderr}")
                audio_to_use = audio_file  # Fallback to original
            else:
                audio_to_use = audio_16k
            
            # Inicializar cliente Deepgram
            deepgram = DeepgramClient(api_key=DEEPGRAM_API_KEY)
            
            # Leer el archivo
            with open(audio_to_use, 'rb') as f:
                buffer_data = f.read()
            
            # Transcribir con nova-3
            response = deepgram.listen.v1.media.transcribe_file(
                request=buffer_data,
                model="nova-3",
                language="es",
                punctuate=True,
                smart_format=True
            )
            
            # Extraer texto
            text = response.results.channels[0].alternatives[0].transcript
            confidence = response.results.channels[0].alternatives[0].confidence if hasattr(response.results.channels[0].alternatives[0], 'confidence') else 0
            
            transcribe_time = time.time() - start_time
            logger.info(f"✅ Texto: '{text}' (conf: {confidence:.2f}, {transcribe_time:.2f}s)")
            
            # Limpiar archivo convertido
            if audio_to_use != audio_file:
                try:
                    audio_16k.unlink()
                except:
                    pass
            
            return text
        except Exception as e:
            logger.error(f"❌ Transcripción error: {e}")
            import traceback
            logger.error(traceback.format_exc())
            return ""
    
    def send_to_n8n(self, text):
        """
        Envía el texto transcrito a N8N y espera nombre de archivo de audio.
        
        Args:
            text: texto transcrito
            
        Returns:
            str: Nombre del archivo de audio o None
        """
        start_time = time.time()
        logger.info(f"📤 Enviando texto a N8N: '{text[:50]}...'")
        
        try:
            payload = {
                'text': text,
                'caller': self.caller,
                'called': self.called,
                'timestamp': datetime.now().isoformat(),
                'conversation_id': self.conversation_id,
                'chunk_number': self.chunk_number
            }
            
            response = requests.post(N8N_WEBHOOK_URL, json=payload, timeout=N8N_RESPONSE_TIMEOUT)
            n8n_time = time.time() - start_time
            
            logger.info(f"✅ N8N respondió: {response.status_code} en {n8n_time:.2f}s")
            
            if response.status_code == 200:
                data = response.json()
                logger.info(f"📦 Respuesta N8N: {data}")
                
                result = {
                    'audio': data.get('audio'),
                    'action': data.get('action'),
                    'tel': data.get('tel')
                }
                
                if result['audio']:
                    logger.info(f"🔊 Audio: {result['audio']}")
                if result['action']:
                    logger.info(f"⚡ Action: {result['action']}")
                if result['tel']:
                    logger.info(f"📞 Transfer to: {result['tel']}")
                
                return result if result['audio'] else None
            else:
                logger.error(f"❌ N8N error HTTP: {response.status_code} - {response.text}")
            
            return None
            
        except requests.exceptions.Timeout:
            logger.error(f"⏱️ Timeout esperando respuesta de N8N (>{N8N_RESPONSE_TIMEOUT}s)")
            return None
        except Exception as e:
            logger.error(f"❌ N8N error: {e}")
            import traceback
            logger.error(traceback.format_exc())
            return None
        
    #lo que seria el send_to_n8n    
    def run_agent_turn(self, text, is_first= False):
        """
        Ejecuta la lógica de la IA
        
        Args:
            text: texto transcrito
            is_first: si es el primer turno o no
            
        Returns:
            str: texto a reproducir de salida
        """
        # Añadir mensaje del usuario si no es el turno inicial
        if not is_first and text:
            self.state["messages"] = limpiar_historial(self.state["messages"])
            self.state["messages"].append(HumanMessage(content=text))

        output_final = None

        # Streaming del grafo
        for mode, chunk in self.agente.stream(self.state, stream_mode=["values", "custom"]):
            if mode == "custom":
                inter = chunk.get("intermedia")
                if inter:
                    logger.info(f"[INTERMEDIO TOOL] {inter}")
                    self.say(inter) # TTS para respuestas intermedias
            elif mode == "values":
                output_final = chunk

        if output_final is None:
            logger.error("❌ Lucia no devolvió estado final")
            return None

        self.state = output_final
        respuesta = self.state.get("respuesta")
        logger.info(f"ESTADO:{self.state.get('estado_actual')} | SLOTS: {self.state.get('slots')}")
        logger.info("Respuesta Elías: " + respuesta)
        return respuesta
    
    def get_intro_audio(self):
        """
        Obtiene el audio de introducción desde N8N.
        
        Returns:
            str: Nombre del archivo de audio de intro o None
        """
        try:
            intro_url = "https://n8nserver.swapenergia.com/webhook/vpbx-dev-intro"
            logger.info(f"📞 Solicitando audio de introducción...")
            
            response = requests.get(intro_url, timeout=5)
            
            if response.status_code == 200:
                data = response.json()
                if 'audio' in data:
                    logger.info(f"✅ Audio de intro recibido: {data['audio']}")
                    return data['audio']
            
            logger.warning(f"⚠️ No se pudo obtener intro: {response.status_code}")
            return None
            
        except Exception as e:
            logger.error(f"❌ Error obteniendo intro: {e}")
            return None
    
    def play_intro(self):
        try:
            start_time = time.time()
            audio_filename = "intro-elias_8k.wav"
            logger.info(f"📁 Buscando archivo: {audio_filename}")
            
            # Buscar en /opt/elias/audios/
            audio_file = BASE_DIR / "mensaje_legal" / audio_filename
            
            if not audio_file.exists():
                logger.error(f"❌ Archivo no encontrado: {audio_file}")
                return False
            
            logger.info(f"✅ Encontrado: {audio_file} ({audio_file.stat().st_size} bytes)")
            
            # Reproducir el audio
            logger.info(f"🔊 Reproduciendo...")
            play_start = time.time()
            self.agi.stream_file(str(audio_file))
            play_time = time.time() - play_start
            
            total_time = time.time() - start_time
            logger.info(f"✅ Reproducido en {play_time:.2f}s (total: {total_time:.2f}s)")
            
            return True
            
        except Exception as e:
            logger.error(f"❌ Error reproduciendo: {e}")
            import traceback
            logger.error(traceback.format_exc())
            return False

    def tts_to_file(self, text):
        """Genera un WAV con Piper y devuelve el nombre de archivo"""
        if not text:
            return None

        try:
            audio_bytes = synthesize_text(text)
            ts = int(time.time() * 1000)
            filename = f"tts_{self.conversation_id}_{ts}.wav"
            audio_path = BASE_DIR / "audios" / filename

            # Guardar archivo original
            temp_path = BASE_DIR / "audios" / f"temp_{filename}"
            with open(temp_path, "wb") as f:
                f.write(audio_bytes)

            # Convertir a formato compatible con Asterisk (8kHz mono)
            import subprocess
            result = subprocess.run(
                ['sox', str(temp_path), '-r', '8000', '-c', '1', str(audio_path)],
                capture_output=True,
                text=True
            )

            # Eliminar archivo temporal
            temp_path.unlink()

            if result.returncode != 0:
                logger.error(f"❌ Error convertiendo audio: {result.stderr}")
                return None

            return filename
        except Exception as e:
            logger.error(f"❌ Error generando TTS: {e}")
            return None

    def play_audio(self, audio_filename):
        """
        Reproduce un archivo de audio local generado por el tts (piper).
        
        Args:
            audio_filename: Nombre del archivo (ej: "a1es.wav")
            
        Returns:
            bool: True si se reprodujo correctamente
        """
        try:
            start_time = time.time()
            
            logger.info(f"📁 Buscando archivo: {audio_filename}")
            
            # Buscar en /opt/elias/audios/
            audio_file = BASE_DIR / "audios" / audio_filename
            
            if not audio_file.exists():
                logger.error(f"❌ Archivo no encontrado: {audio_file}")
                return False
            
            logger.info(f"✅ Encontrado: {audio_file} ({audio_file.stat().st_size} bytes)")
            
            # Reproducir el audio
            logger.info(f"🔊 Reproduciendo...")
            play_start = time.time()
            self.agi.stream_file(str(audio_file))
            play_time = time.time() - play_start
            
            total_time = time.time() - start_time
            logger.info(f"✅ Reproducido en {play_time:.2f}s (total: {total_time:.2f}s)")
            
            return True
            
        except Exception as e:
            logger.error(f"❌ Error reproduciendo: {e}")
            import traceback
            logger.error(traceback.format_exc())
            return False

    def say(self, text: str):
        """Genera TTS y lo reproduce reutilizando play_audio()."""
        filename = self.tts_to_file(text)
        if not filename:
            logger.error(f"❌ Error generando TTS: {filename}")
            return False
        logger.info(f"✅ TTS generado: {filename}")
        return self.play_audio(filename)

    def transfer_via_dial(self, destination):
        """
        Realiza una transferencia usando EXEC Dial con canal Local.
        Usa Local/ para pasar por el dialplan de rutas salientes de VitalPBX.
        Esto respeta las rutas, CID, y permisos configurados en VitalPBX.
        
        El AGI se bloqueará durante el Dial, manteniendo el canal vivo.
        Cuando el Dial termine (por hangup de cualquier lado), el AGI continuará.
        
        Args:
            destination: número de teléfono destino (ya normalizado)
            
        Returns:
            bool: True si la llamada se completó, False si falló
        """
        try:
            current_channel = self.agi.get_channel()
            logger.info(f"📞 Iniciando transferencia desde {current_channel} a {destination}")
            
            # Usar Local/ para pasar por el dialplan de rutas salientes
            # Esto respeta las rutas, CID, y permisos de VitalPBX
            dial_string = f"Local/{destination}@T5_cos-all-post"
            
            logger.info(f"🔌 Dial string: {dial_string}")
            
            # Opciones del Dial:
            # - 90: timeout en segundos
            # - t: permite transfer desde destino
            # - T: permite transfer desde origen
            # - m: music on hold mientras conecta (o usar 'r' para ringback)
            result = self.agi._cmd(f'EXEC Dial {dial_string},90,tTm')
            
            logger.info(f"📝 Dial result: {result}")
            
            # Verificar resultado
            dialstatus_response = self.agi._cmd('GET VARIABLE DIALSTATUS')
            logger.info(f"📊 DIALSTATUS response: {dialstatus_response}")
            
            # Extraer el valor de DIALSTATUS
            dialstatus = ""
            if "(" in dialstatus_response and ")" in dialstatus_response:
                dialstatus = dialstatus_response.split("(")[1].split(")")[0]
            
            logger.info(f"📊 DIALSTATUS: {dialstatus}")
            
            if dialstatus == "ANSWER":
                logger.info(f"✅ Transferencia completada - llamada contestada y finalizada")
                return True
            else:
                logger.warning(f"⚠️ Transferencia terminó con estado: {dialstatus}")
                return False
                
        except Exception as e:
            logger.error(f"❌ Error en transfer_via_dial: {e}")
            import traceback
            logger.error(traceback.format_exc())
            return False
    
    def colgar(self):
        """Llamado desde la tool colgar_llamada para terminar la conversación."""
        logger.info("📴 Backend: Lucía ha solicitado finalizar la llamada")
        self.stop_requested = True

    def handle_transfer(self, tel):
        """
        Intenta transferir la llamada al número especificado usando EXEC Dial.
        
        Según AGI docs: "If the command is EXEC Dial, AGI communication is 
        blocked until the call is done" - esto mantiene la llamada activa.
        
        Args:
            tel: número de teléfono destino
            
        Returns:
            bool: True si transfer exitoso, False si falla
        """
        try:
            # Normalizar número: agregar +34 si es número español sin prefijo
            normalized_tel = tel
            if tel and not tel.startswith('+') and len(tel) == 9 and tel[0] in ['6', '7', '8', '9']:
                normalized_tel = f'+34{tel}'
                logger.info(f"🔄 Número normalizado: {tel} → {normalized_tel}")
            
            logger.info(f"📞 Transfiriendo llamada a: {normalized_tel}")
            
            # Usar EXEC Dial con Local/ - bloqueará hasta que la llamada termine
            # Este método funciona correctamente (probado en extensión 9998)
            success = self.transfer_via_dial(normalized_tel)
            
            if success:
                logger.info(f"✅ Transferencia completada a {normalized_tel}")
                return True
            else:
                logger.error(f"❌ Transferencia fallida a {normalized_tel}")
                return False
                
        except Exception as e:
            logger.error(f"❌ Error en transferencia: {e}")
            import traceback
            logger.error(traceback.format_exc())
            return False
    
    def run(self):
        """Loop principal de conversación"""
        logger.info("=== INICIO ===")
        
        try:
            # Contestar
            self.agi.answer()
            time.sleep(0.5)

             # Reproducir audio de introducción
            intro_audio = self.play_intro()
            
            # Turno inicial - habla el agente
            intro_audio = self.run_agent_turn(text=None, is_first=True)
            if intro_audio:
                logger.info(f"🎵 Reproduciendo introducción: {intro_audio}")
                self.say(intro_audio) #play_audio por say
            else:
                logger.warning("⚠️ No se pudo obtener audio de introducción")
            
            # Loop conversacional
            for turn in range(100):  # Máximo 100 turnos
                turn_start = time.time()
                logger.info(f"\n=== Turno {turn + 1} ===")
                
                # 1. Grabar
                audio_file = self.record_chunk()
                if not audio_file:
                    logger.error("❌ Sin audio, finalizando conversación")
                    self._play_error_and_hangup()
                    break
                
                # 2. Transcribir
                text = self.transcribe(audio_file)
                if not text or len(text.strip()) == 0:
                    logger.warning("⚠️ Sin texto detectado, esperando nueva entrada...")
                    continue
                
                # 3. Enviar al grafo del agente
                respuesta = self.run_agent_turn(text)
                if not respuesta:
                    logger.error("❌ El agente no devolvió texto, finalizando")
                    self._play_error_and_hangup()
                    break

                #colgar la llamada si el agente invoca esa herramienta
                if self.stop_requested:
                    break


                # 4. Reproducir respuesta
                if not self.say(respuesta):
                    logger.error("❌ Error reproduciendo respuesta, finalizando")
                    self._play_error_and_hangup()
                    break
                
                turn_time = time.time() - turn_start
                logger.info(f"⏱️ Turno completado en {turn_time:.2f}s")
                
                time.sleep(0.3)
            
            self._cleanup_recordings()
            logger.info("=== FIN ===")
            
        except KeyboardInterrupt:
            logger.info("⚠️ Interrumpido")
        except Exception as e:
            logger.error(f"❌ Error fatal: {e}")
            import traceback
            logger.error(traceback.format_exc())
            self._play_error_and_hangup()
    
    def _cleanup_recordings(self):
        """Elimina los archivos de grabación de esta conversación"""
        try:
            logger.info("🗑️ Limpiando recordings...")
            deleted = 0
            for file in RECORDINGS_DIR.glob(f"call_{self.conversation_id}*.wav"):
                file.unlink()
                deleted += 1
            logger.info(f"✅ Eliminados {deleted} archivos de grabación")
        except Exception as e:
            logger.error(f"⚠️ Error limpiando recordings: {e}")
    

    def _play_error_and_hangup(self):
        """Reproduce mensaje de error y termina la llamada"""
        try:
            logger.info("🔊 Reproduciendo mensaje de error...")
            self.agi.stream_file('/usr/share/asterisk/sounds/en/vm-goodbye')
        except:
            pass


# ==================== MAIN ====================
def main():
    """Punto de entrada"""
    try:
        agi = AGI()
        handler = ConversationHandler(agi)
        handler.run()
    except Exception as e:
        logger.error(f"❌ Fatal: {e}")
        sys.exit(1)


if __name__ == '__main__':
    main()
