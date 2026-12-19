"""QLoRA fine-tuning template for TradeCursor exported ChatML JSONL datasets.

Supports **Qwen 3 8B** and **Qwen 3 14B** via either:
  - ``unsloth`` (fast 4-bit QLoRA, recommended on CUDA GPUs / Colab / RunPod), or
  - ``peft`` (standard Hugging Face ``transformers`` + ``peft`` + ``trl`` fallback).

NOTE: Training is meant to run on a dedicated GPU workstation or cloud GPU, NOT on
the TradeCursor target laptop (Ryzen 7 8845H, single active LLM slot policy).
Only the resulting compact ``.gguf`` LoRA adapter (~50-200 MB) is copied back into
TradeCursor and attached to a base model in **Model Hub** (``lora_path``).

Example workflow:
    1. Export sanitized JSONL from TradeCursor:
       POST /api/v1/dataset/export
       -> data/datasets/tradecursor_lora_YYYYMMDD_HHMMSS.jsonl

    2. Double-check zero PII/secrets before uploading to any training host!

    3. Train QLoRA adapter (Unsloth):
       python scripts/train_lora_template.py \\
           --dataset data/datasets/tradecursor_lora_20261219_120000.jsonl \\
           --model Qwen/Qwen3-8B \\
           --output-dir outputs/tradecursor-qwen3-8b-lora \\
           --backend unsloth \\
           --epochs 3

       Or for Qwen 3 14B (PEFT fallback):
       python scripts/train_lora_template.py \\
           --dataset data/datasets/tradecursor_lora_20261219_120000.jsonl \\
           --model Qwen/Qwen3-14B \\
           --output-dir outputs/tradecursor-qwen3-14b-lora \\
           --backend peft \\
           --epochs 2

    4. Convert PEFT LoRA adapter to ``.gguf`` for llama.cpp / TradeCursor Model Hub:
       python /path/to/llama.cpp/convert_lora_to_gguf.py \\
           outputs/tradecursor-qwen3-8b-lora/adapter \\
           --outfile outputs/tradecursor-qwen3-8b-lora.gguf \\
           --outtype f16

    5. (Optional) Register ``tradecursor-qwen3-8b-lora.gguf`` as ``lora_path`` in
       TradeCursor Model Hub alongside ``Qwen3-8B-Q4_K_M.gguf``.
       llama-server launches with:
         llama-server -m Qwen3-8B-Q4_K_M.gguf --lora tradecursor-qwen3-8b-lora.gguf ...
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

TARGET_MODULES: tuple[str, ...] = (
    "q_proj",
    "k_proj",
    "v_proj",
    "o_proj",
    "gate_proj",
    "up_proj",
    "down_proj",
)

GGUF_CONVERSION_TEMPLATE = """
Next step — convert the saved LoRA adapter to GGUF for TradeCursor Model Hub:

  python /path/to/llama.cpp/convert_lora_to_gguf.py \\
      {adapter_dir} \\
      --outfile {gguf_out} \\
      --outtype f16

Then place {gguf_out} under TradeCursor's data/models/ directory and set it as
the active profile's ``lora_path`` in Model Hub.
"""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Fine-tune Qwen 3 8B/14B QLoRA adapter on TradeCursor ChatML JSONL.",
    )
    parser.add_argument(
        "--dataset",
        type=Path,
        required=True,
        help="Path to exported tradecursor_lora_*.jsonl file.",
    )
    parser.add_argument(
        "--model",
        type=str,
        default="Qwen/Qwen3-8B",
        help="Base Hugging Face model ID (e.g. Qwen/Qwen3-8B or Qwen/Qwen3-14B).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("outputs/tradecursor-lora"),
        help="Directory for checkpoints and final LoRA adapter.",
    )
    parser.add_argument(
        "--backend",
        choices=("unsloth", "peft"),
        default="unsloth",
        help="Training backend (default: unsloth).",
    )
    parser.add_argument("--epochs", type=int, default=3, help="Number of epochs.")
    parser.add_argument("--lr", type=float, default=2e-4, help="Learning rate.")
    parser.add_argument("--batch-size", type=int, default=2, help="Per-device batch size.")
    parser.add_argument("--grad-accum", type=int, default=4, help="Gradient accumulation steps.")
    parser.add_argument("--lora-r", type=int, default=16, help="LoRA rank.")
    parser.add_argument("--lora-alpha", type=int, default=32, help="LoRA alpha.")
    parser.add_argument("--max-seq-len", type=int, default=4096, help="Max sequence length.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate dataset JSONL structure and print planned commands without training.",
    )
    return parser.parse_args()


def load_jsonl_records(dataset_path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    with dataset_path.open("r", encoding="utf-8") as fh:
        for line_no, line in enumerate(fh, start=1):
            stripped = line.strip()
            if not stripped:
                continue
            item = json.loads(stripped)
            if not isinstance(item, dict) or "messages" not in item:
                raise ValueError(f"Line {line_no}: expected JSON object with 'messages' key.")
            records.append(item)
    return records


def format_chatml(tokenizer: Any, record: dict[str, Any]) -> str:
    messages = record.get("messages", [])
    tools = record.get("tools") or None
    if hasattr(tokenizer, "apply_chat_template"):
        return str(
            tokenizer.apply_chat_template(
                messages,
                tools=tools,
                tokenize=False,
                add_generation_prompt=False,
            )
        )
    parts: list[str] = []
    for msg in messages:
        role = msg.get("role", "user")
        content = msg.get("content", "")
        parts.append(f"<|im_start|>{role}\n{content}<|im_end|>")
    return "\n".join(parts)


def train_with_unsloth(args: argparse.Namespace, records: list[dict[str, Any]]) -> Path:
    from datasets import Dataset  # type: ignore[import-not-found]
    from trl import SFTTrainer  # type: ignore[import-not-found]
    from unsloth import FastLanguageModel  # type: ignore[import-not-found]

    model, tokenizer = FastLanguageModel.from_pretrained(
        model_name=args.model,
        max_seq_length=args.max_seq_len,
        dtype=None,
        load_in_4bit=True,
    )
    model = FastLanguageModel.get_peft_model(
        model,
        r=args.lora_r,
        lora_alpha=args.lora_alpha,
        lora_dropout=0.0,
        target_modules=list(TARGET_MODULES),
        bias="none",
        use_gradient_checkpointing="unsloth",
        random_state=42,
    )

    texts = [format_chatml(tokenizer, rec) for rec in records]
    ds = Dataset.from_dict({"text": texts})

    from transformers import TrainingArguments  # type: ignore[import-not-found]

    trainer = SFTTrainer(
        model=model,
        tokenizer=tokenizer,
        train_dataset=ds,
        dataset_text_field="text",
        max_seq_length=args.max_seq_len,
        args=TrainingArguments(
            output_dir=str(args.output_dir),
            per_device_train_batch_size=args.batch_size,
            gradient_accumulation_steps=args.grad_accum,
            num_train_epochs=args.epochs,
            learning_rate=args.lr,
            bf16=True,
            logging_steps=5,
            save_strategy="epoch",
            report_to="none",
        ),
    )
    trainer.train()

    adapter_dir = args.output_dir / "adapter"
    adapter_dir.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(str(adapter_dir))
    tokenizer.save_pretrained(str(adapter_dir))
    return adapter_dir


def train_with_peft(args: argparse.Namespace, records: list[dict[str, Any]]) -> Path:
    from datasets import Dataset  # type: ignore[import-not-found]
    from peft import LoraConfig, get_peft_model  # type: ignore[import-not-found]
    from transformers import (  # type: ignore[import-not-found]
        AutoModelForCausalLM,
        AutoTokenizer,
        BitsAndBytesConfig,
        TrainingArguments,
    )
    from trl import SFTTrainer  # type: ignore[import-not-found]

    bnb_config = BitsAndBytesConfig(
        load_in_4bit=True,
        bnb_4bit_quant_type="nf4",
        bnb_4bit_use_double_quant=True,
    )
    tokenizer = AutoTokenizer.from_pretrained(args.model)
    model = AutoModelForCausalLM.from_pretrained(
        args.model,
        quantization_config=bnb_config,
        device_map="auto",
    )
    lora_config = LoraConfig(
        r=args.lora_r,
        lora_alpha=args.lora_alpha,
        target_modules=list(TARGET_MODULES),
        lora_dropout=0.05,
        bias="none",
        task_type="CAUSAL_LM",
    )
    model = get_peft_model(model, lora_config)

    texts = [format_chatml(tokenizer, rec) for rec in records]
    ds = Dataset.from_dict({"text": texts})

    trainer = SFTTrainer(
        model=model,
        tokenizer=tokenizer,
        train_dataset=ds,
        dataset_text_field="text",
        max_seq_length=args.max_seq_len,
        args=TrainingArguments(
            output_dir=str(args.output_dir),
            per_device_train_batch_size=args.batch_size,
            gradient_accumulation_steps=args.grad_accum,
            num_train_epochs=args.epochs,
            learning_rate=args.lr,
            bf16=True,
            logging_steps=5,
            save_strategy="epoch",
            report_to="none",
        ),
    )
    trainer.train()

    adapter_dir = args.output_dir / "adapter"
    adapter_dir.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(str(adapter_dir))
    tokenizer.save_pretrained(str(adapter_dir))
    return adapter_dir


def main() -> None:
    args = parse_args()
    if not args.dataset.exists():
        raise FileNotFoundError(f"Dataset file not found: {args.dataset}")

    records = load_jsonl_records(args.dataset)
    print(f"Loaded {len(records)} ChatML records from {args.dataset}")

    adapter_dir = args.output_dir / "adapter"
    gguf_out = args.output_dir / f"{args.output_dir.name}.gguf"

    if args.dry_run:
        print(f"Dry run OK (backend={args.backend}, model={args.model}).")
        print(GGUF_CONVERSION_TEMPLATE.format(adapter_dir=adapter_dir, gguf_out=gguf_out))
        return

    if not records:
        raise ValueError("Dataset is empty — export at least one example first.")

    if args.backend == "unsloth":
        saved_dir = train_with_unsloth(args, records)
    else:
        saved_dir = train_with_peft(args, records)

    print(f"LoRA adapter saved to {saved_dir}")
    print(GGUF_CONVERSION_TEMPLATE.format(adapter_dir=saved_dir, gguf_out=gguf_out))


if __name__ == "__main__":
    main()
