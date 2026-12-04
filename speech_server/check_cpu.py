"""Check the Qwen audio encoder on CPU using tiny random parameters, without weights."""
import os


def main():
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    import torch
    from qwen_asr.core.transformers_backend.configuration_qwen3_asr import Qwen3ASRAudioEncoderConfig
    from qwen_asr.core.transformers_backend.modeling_qwen3_asr import Qwen3ASRAudioEncoder

    torch.set_num_threads(2)
    config = Qwen3ASRAudioEncoderConfig(encoder_layers=1, encoder_attention_heads=2,
        d_model=32, encoder_ffn_dim=64, output_dim=32, downsample_hidden_size=8)
    encoder = Qwen3ASRAudioEncoder(config).float().cpu().eval()
    with torch.inference_mode():
        out = encoder(torch.zeros((128,80)), feature_lens=torch.tensor([80])).last_hidden_state
    if out.device.type != "cpu" or out.shape != (10,32) or not torch.isfinite(out).all():
        raise RuntimeError("Unexpected CPU encoder result")
    print(f"Qwen CPU encoder OK, torch {torch.__version__}, output {tuple(out.shape)}")


if __name__ == "__main__":
    main()
