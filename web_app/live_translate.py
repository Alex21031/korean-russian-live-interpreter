"""Connection settings for Gemini Live Translate."""

ENDPOINT = 'wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent'
TRANSLATE_MODEL = 'gemini-3.5-live-translate-preview'


def translate_setup():
    return {
        "setup": {
            "model": f"models/{TRANSLATE_MODEL}",
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "translationConfig": {"targetLanguageCode": "ko", "echoTargetLanguage": False},
            },
            "inputAudioTranscription": {},
            "outputAudioTranscription": {},
        }
    }
