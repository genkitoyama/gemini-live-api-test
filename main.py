"""
Gemini Live API 音声対話デモ

マイクから音声を取得し、Gemini Live API にリアルタイムで送信。
Gemini の音声応答をスピーカーから再生する双方向音声対話デモ。

使い方:
  1. .env に GOOGLE_API_KEY を設定
  2. pip install -r requirements.txt
  3. python main.py
"""

import asyncio
import json
import os
import re
import sys
import urllib.request

import pyaudio
from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv()

# --- API 設定 ---
API_KEY = os.getenv("GOOGLE_API_KEY")
if not API_KEY:
    print("エラー: GOOGLE_API_KEY が設定されていません。")
    print(".env ファイルに GOOGLE_API_KEY=your-key を記載してください。")
    sys.exit(1)

client = genai.Client(api_key=API_KEY)

MODEL = "gemini-2.5-flash-native-audio-preview-12-2025"

TOOLS = [
    {
        "function_declarations": [
            {
                "name": "get_pokemon_info",
                "description": (
                    "ポケモンの情報を取得する。"
                    "ユーザーが日本語でポケモン名を言った場合は、対応する英語名（小文字）に変換して渡すこと。"
                    "例: ピカチュウ→pikachu、リザードン→charizard、ミュウツー→mewtwo"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "ポケモンの英語名（小文字）。例: pikachu, charizard, mewtwo",
                        }
                    },
                    "required": ["name"],
                },
            }
        ]
    },
    {"google_search": {}},
]

CONFIG = {
    "response_modalities": ["AUDIO"],
    "system_instruction": (
        "あなたは親切で丁寧な日本語のAIアシスタントです。"
        "【最重要ルール】ユーザーが「ねえGemini」「ねぇGemini」「ねえジェミニ」「ねぇジェミニ」など、"
        "あなたに呼びかけてから話しかけた場合のみ応答してください。"
        "呼びかけがない発話には一切応答せず、完全に沈黙してください。"
        "呼びかけがあった場合は、自然な日本語で音声会話してください。"
        "会話が始まったら、その話題が終わるまでは呼びかけなしでも応答を続けてください。"
        "ポケモンの情報を聞かれたら、必ず get_pokemon_info ツールを使って正確な情報を取得してから回答してください。"
        "自分の知識だけでは正確に答えられない質問（最新のニュース、天気、時事問題、知らない事柄など）には、"
        "google_search を使ってウェブ検索し、最新の情報をもとに回答してください。"
    ),
    "input_audio_transcription": {},
    "output_audio_transcription": {},
    "tools": TOOLS,
}

# --- オーディオ設定 ---
FORMAT = pyaudio.paInt16
CHANNELS = 1
SEND_SAMPLE_RATE = 16000    # マイク入力: 16kHz
RECEIVE_SAMPLE_RATE = 24000  # スピーカー出力: 24kHz
CHUNK_SIZE = 1024

# --- グローバル ---
pya = pyaudio.PyAudio()
audio_queue_output: asyncio.Queue[bytes] = asyncio.Queue()
audio_queue_mic: asyncio.Queue[dict] = asyncio.Queue(maxsize=5)
audio_stream: pyaudio.Stream | None = None

# Gemini の文字起こしに漏れる内部トークン (<ctrl46> 等) を除去する正規表現
_CTRL_TOKEN_RE = re.compile(r"<ctrl\d+>")


def _clean_transcription(text: str) -> str:
    """文字起こしテキストからコントロールトークンを除去する。"""
    return _CTRL_TOKEN_RE.sub("", text)


async def fetch_pokemon(name: str) -> dict:
    """PokeAPI からポケモン情報を取得する。"""
    url = f"https://pokeapi.co/api/v2/pokemon/{name.lower()}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "gemini-live-demo"})
        resp = await asyncio.to_thread(urllib.request.urlopen, req)
        data = json.loads(resp.read())
        return {
            "name": data["name"],
            "id": data["id"],
            "types": [t["type"]["name"] for t in data["types"]],
            "height": data["height"] / 10,  # dm → m
            "weight": data["weight"] / 10,  # hg → kg
            "abilities": [a["ability"]["name"] for a in data["abilities"]],
            "stats": {
                s["stat"]["name"]: s["base_stat"] for s in data["stats"]
            },
        }
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {"error": f"ポケモン '{name}' が見つかりませんでした。"}
        return {"error": f"API エラー: {e.code}"}
    except Exception as e:
        return {"error": f"通信エラー: {e}"}


async def listen_audio():
    """マイクから音声を取得してキューに入れる。"""
    global audio_stream
    mic_info = pya.get_default_input_device_info()
    audio_stream = await asyncio.to_thread(
        pya.open,
        format=FORMAT,
        channels=CHANNELS,
        rate=SEND_SAMPLE_RATE,
        input=True,
        input_device_index=mic_info["index"],
        frames_per_buffer=CHUNK_SIZE,
    )
    print("マイク準備完了")
    while True:
        data = await asyncio.to_thread(
            audio_stream.read, CHUNK_SIZE, exception_on_overflow=False
        )
        await audio_queue_mic.put({"data": data, "mime_type": "audio/pcm"})


async def send_audio(session):
    """マイク音声を Gemini Live API へ送信する。"""
    while True:
        msg = await audio_queue_mic.get()
        await session.send_realtime_input(audio=msg)


async def receive_audio(session):
    """Gemini からの音声応答を受信し、文字起こしを表示する。"""
    input_buf = ""   # ユーザー発話の蓄積バッファ
    output_buf = ""  # Gemini 発話の蓄積バッファ

    while True:
        turn = session.receive()
        interrupted = False
        async for response in turn:
            # --- Function Calling の処理 ---
            if response.tool_call:
                function_responses = []
                for fc in response.tool_call.function_calls:
                    print(f"\n🔧 ツール呼び出し: {fc.name}({fc.args})")
                    if fc.name == "get_pokemon_info":
                        result = await fetch_pokemon(fc.args["name"])
                    else:
                        result = {"error": f"未知のツール: {fc.name}"}
                    function_responses.append(
                        types.FunctionResponse(
                            id=fc.id,
                            name=fc.name,
                            response={"result": result},
                        )
                    )
                await session.send_tool_response(
                    function_responses=function_responses
                )

            # --- 通常の音声応答 ---
            server = response.server_content
            if server:
                if server.interrupted:
                    interrupted = True
                # ユーザー音声の文字起こし（バッファに蓄積してリアルタイム更新）
                if server.input_transcription and server.input_transcription.text:
                    # output_buf が残っていれば先に確定
                    if output_buf:
                        print(flush=True)
                        output_buf = ""
                    cleaned = _clean_transcription(server.input_transcription.text)
                    input_buf += cleaned.replace(" ", "")
                    line = f"🎤 あなた: {input_buf}"
                    print(f"\r\033[K{line}", end="", flush=True)

                # Gemini 音声の文字起こし（バッファに蓄積してリアルタイム更新）
                if server.output_transcription and server.output_transcription.text:
                    # input_buf が残っていれば先に確定
                    if input_buf:
                        print(flush=True)
                        input_buf = ""
                    output_buf += _clean_transcription(server.output_transcription.text)
                    line = f"🤖 Gemini: {output_buf}"
                    print(f"\r\033[K{line}", end="", flush=True)

                # 音声データをキューに入れる
                if server.model_turn:
                    for part in server.model_turn.parts:
                        if part.inline_data and isinstance(part.inline_data.data, bytes):
                            audio_queue_output.put_nowait(part.inline_data.data)

        # ターン終了: バッファを確定（改行）してクリア
        if input_buf or output_buf:
            print(flush=True)
            input_buf = ""
            output_buf = ""

        # 割り込み（バージイン）時のみキューをクリア
        if interrupted:
            while not audio_queue_output.empty():
                audio_queue_output.get_nowait()


async def play_audio():
    """キューの音声データをスピーカーから再生する。"""
    stream = await asyncio.to_thread(
        pya.open,
        format=FORMAT,
        channels=CHANNELS,
        rate=RECEIVE_SAMPLE_RATE,
        output=True,
    )
    print("スピーカー準備完了")
    while True:
        data = await audio_queue_output.get()
        await asyncio.to_thread(stream.write, data)


async def run():
    """メインの対話ループ。"""
    print(f"モデル: {MODEL}")
    print("Gemini Live API に接続中...")

    try:
        async with client.aio.live.connect(
            model=MODEL, config=CONFIG
        ) as session:
            print("接続完了! 話しかけてください (Ctrl+C で終了)")
            print("-" * 50)

            async with asyncio.TaskGroup() as tg:
                tg.create_task(listen_audio())
                tg.create_task(send_audio(session))
                tg.create_task(receive_audio(session))
                tg.create_task(play_audio())

    except asyncio.CancelledError:
        pass
    except Exception as e:
        print(f"\nエラー: {e}")
    finally:
        if audio_stream:
            audio_stream.close()
        pya.terminate()
        print("\n接続を終了しました。")


if __name__ == "__main__":
    print("=" * 50)
    print("  Gemini Live API 音声対話デモ")
    print("=" * 50)
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        print("\n中断しました。")
