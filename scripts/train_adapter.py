"""Opt-in Unsloth LoRA pilot, on a separate supported training machine."""

import argparse
import json
import os
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "model", type=Path, help="Local base model including its chat template"
    )
    parser.add_argument(
        "dataset", type=Path, help="Directory exported by prepare_training.py"
    )
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.output.exists() or not args.model.is_dir():
        parser.error("Use a local model and a new output directory")
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    from unsloth import FastLanguageModel
    from datasets import Dataset
    from trl import SFTConfig, SFTTrainer

    model, tokenizer = FastLanguageModel.from_pretrained(
        model_name=str(args.model.resolve()), max_seq_length=2048, load_in_4bit=True
    )
    model = FastLanguageModel.get_peft_model(
        model,
        r=8,
        lora_alpha=16,
        lora_dropout=0,
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj"],
        random_state=3407,
    )

    def corpus(split):
        data = []
        for line in (
            (args.dataset / f"{split}.jsonl").read_text(encoding="utf-8").splitlines()
        ):
            turns = json.loads(line)["messages"]
            for turn in turns:
                for call in turn.get("tool_calls", []):
                    call["function"]["arguments"] = json.loads(
                        call["function"]["arguments"]
                    )
            rendered = tokenizer.apply_chat_template(
                turns, tokenize=False, add_generation_prompt=False
            )
            if any(
                call["function"]["name"] not in rendered
                for t in turns
                for call in t.get("tool_calls", [])
            ):
                raise ValueError("Base chat template dropped a tool call")
            data.append({"text": rendered})
        return Dataset.from_list(data)

    trainer = SFTTrainer(
        model=model,
        processing_class=tokenizer,
        train_dataset=corpus("train"),
        eval_dataset=corpus("validation"),
        args=SFTConfig(
            output_dir=str(args.output / "run"),
            dataset_text_field="text",
            per_device_train_batch_size=1,
            gradient_accumulation_steps=4,
            num_train_epochs=1,
            learning_rate=0.0001,
            seed=3407,
            report_to="none",
            eval_strategy="epoch",
            save_strategy="no",
        ),
    )
    trainer.train()
    model.save_pretrained(args.output / "adapter")
    tokenizer.save_pretrained(args.output / "adapter")


if __name__ == "__main__":
    main()
