# Local listening models (used by ears.py)

- `silero_vad.onnx`: Silero VAD (MIT), https://github.com/snakers4/silero-vad
- `smart_turn_v3.onnx`: Pipecat Smart Turn v3.2 CPU (BSD-2-Clause), https://huggingface.co/pipecat-ai/smart-turn-v3

Both run on the CPU inside the CRM process. If they or onnxruntime/numpy are missing, the agent
falls back to its energy detector and text rules.
