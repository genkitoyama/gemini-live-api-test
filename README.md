# Gemini Live API 音声対話デモ

Gemini Live API を使って、マイクとスピーカーでリアルタイム音声対話するPythonデモです。

## セットアップ

### 1. PortAudio のインストール (PyAudio の依存)

```bash
brew install portaudio
```

### 2. 仮想環境の作成とパッケージのインストール

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### 3. API キーの設定

```bash
cp .env.example .env
```

`.env` を編集して Google AI Studio の API キーを設定:

```
GOOGLE_API_KEY=your-api-key-here
```

API キーは https://aistudio.google.com/apikey から取得できます。

## 実行

```bash
source venv/bin/activate
python main.py
```

起動後、マイクに向かって話しかけるとGeminiが音声で応答します。
`Ctrl+C` で終了。

## 注意事項

- エコー防止のため**ヘッドフォン推奨**
- マイク入力: 16kHz / 16-bit PCM / モノラル
- スピーカー出力: 24kHz / 16-bit PCM / モノラル
