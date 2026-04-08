import os
import requests

API_URL = "https://router.huggingface.co/replicate/v1/predictions"
HF_TOKEN = os.getenv("HF_TOKEN")

if not HF_TOKEN:
    raise RuntimeError("HF_TOKEN no está definido en el entorno")

headers = {
    "Authorization": f"Bearer {HF_TOKEN}",
}

def query(payload):
    response = requests.post(API_URL, headers=headers, json=payload)
    print(f"Response: {response.status_code} {response.text}")
    return response.json()

audio, sampling_rate = query({
    "text": "The answer to the universe is 42",
})
# You can access the audio with IPython.display for example
from IPython.display import Audio
Audio(audio, rate=sampling_rate)
