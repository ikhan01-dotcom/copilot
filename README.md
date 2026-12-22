# Interview Copilot

A Windows desktop app and offline study page for embedded systems and electronics interviews. Includes English and Hinglish answers, short recall cues, numbered explanations and 103 practice questions.

## Offline practice hvhjh

Open **Practice.html** in a browser. Filter by topic or difficulty, try answering from the cues, then reveal the answer. No account or API key is needed for the study page.

## Desktop app

Use Python 3.12 on Windows with Tk installed. In PowerShell, run these commands from the repository directory.

```powershell
python -m pip install -r requirements.txt
python copilot_overlay.py
```

After installing dependencies, you can also use **Start.bat**. Dismiss the API settings prompt to try a saved question such as “What is priority inversion?” Select English, Hinglish or Both. To customize the sample profile, copy profile.example.json to user_profile.json and edit the copy.

## Privacy

Keep config.json, user_profile.json, custom questions and generated personal pages private. API settings can be stored locally in plaintext. The default ignore rules exclude local settings and model files. The shared question bank and Practice.html are tracked, so review both before publishing any edits.

Typed questions matching a saved answer are handled locally. Unmatched questions may send the question, recent conversation and profile context to configured AI providers. Auto mode can contact several providers in parallel. Voice input can send audio to speech services, including Google speech recognition. Screen analysis sends screen content to a configured vision provider. Use recording and screen capture only with permission. For entirely offline study use Practice.html.

## Optional local components

The app can use a local llama.cpp server and Vosk. Model weights and executables are separate downloads. The current loader expects the following paths under local_ai.

- runtime/llama-server.exe and its runtime libraries from llama.cpp for Windows
- qwen.gguf from Qwen2.5-3B-Instruct-GGUF, Q4_K_M (2,104,932,768 bytes)
- vosk-model-small-en-in-0.4/ containing the extracted model, with the vosk Python package installed

## Development

Edit practice_bank.txt to change the shared cards. Run the following commands to rebuild the study page and check the app on Windows.

```powershell
python build_practice.py
python -m unittest discover
```
