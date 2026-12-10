"""Run VSR 1.4 STTN Auto on RGB24 frame bands in the separate CPU environment."""
import ctypes
import os
from pathlib import Path
import sys

def main():
    ctypes.windll.kernel32.SetDllDirectoryW(None)
    import numpy as np
    import torch
    sys.path.insert(0, sys.argv[1])
    from backend.inpaint.sttn.auto_sttn import InpaintGenerator

    torch.set_num_threads(min(4, os.cpu_count() or 1))
    model = InpaintGenerator().eval()
    model.load_state_dict(torch.load(sys.argv[2], map_location="cpu", weights_only=True)["netG"])
    pixels = 640 * 120 * 3
    source = sys.stdin.buffer
    past = []
    processed = 0
    counter = Path(sys.argv[3])
    with torch.inference_mode():
        def features():
            data = source.read(pixels)
            if not data:
                return None
            if len(data) != pixels:
                raise ValueError("Incomplete video frame")
            rgb = np.frombuffer(data, np.uint8).copy().reshape(120, 640, 3)
            tensor = torch.from_numpy(rgb).permute(2, 0, 1).float().unsqueeze(0)
            return model.encoder(tensor.div_(127.5).sub_(1))
        pending = []
        while True:
            while len(pending) < 5:
                item = features()
                if item is None:
                    break
                pending.append(item)
            if not pending:
                break
            count = min(3, len(pending))
            features_in = torch.cat(past + pending, dim=0)
            repaired = model.infer(features_in)[len(past):len(past)+count]
            frames = model.decoder(repaired).tanh().add_(1).mul_(127.5).byte()
            sys.stdout.buffer.write(frames.permute(0, 2, 3, 1).contiguous().numpy().tobytes())
            processed += count
            # Progress is advisory. A reader temporarily holding the file must not abort inference.
            pending_status = counter.with_suffix(".next")
            try:
                pending_status.write_text(str(processed), encoding="ascii")
                pending_status.replace(counter)
            except OSError:
                pass
            past = (past + pending[:count])[-2:]
            pending = pending[count:]


if __name__ == "__main__":
    main()
