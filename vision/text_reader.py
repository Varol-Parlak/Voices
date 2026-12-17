from contextlib import closing

import ollama
from providers import OLLAMA_URL


def read_text(image, prompt):
    stream = ollama.Client(host=OLLAMA_URL, timeout=90).chat(
        model='minicpm-v',
        messages=[{
            'role': 'user',
            'content': prompt,
            'images': [image]
        }],
        keep_alive=0,
        options={
            'num_ctx': 4096,
            'num_predict': 1024
        },
        stream=True
    )

    with closing(stream):
        for chunk in stream:
            content = chunk['message'].get('content', '')
            if content:
                yield content
