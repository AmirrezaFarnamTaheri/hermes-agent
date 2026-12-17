import { useEffect, useRef, useState } from "react";
import { Button } from "@nous-research/ui/ui/components/button";

interface Point {
  x: number;
  y: number;
}

const arrows: Record<string, Point> = {
  ArrowUp: { x: 0, y: -1 },
  ArrowDown: { x: 0, y: 1 },
  ArrowLeft: { x: -1, y: 0 },
  ArrowRight: { x: 1, y: 0 },
};

function draw(canvas: HTMLCanvasElement, image: HTMLImageElement, point: Point) {
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  const { width, height } = canvas;
  ctx.clearRect(0, 0, width, height);
  ctx.drawImage(image, 0, 0, width, height);
  const radius = Math.max(6, Math.min(width, height) / 30);
  ctx.beginPath();
  ctx.arc(point.x * width, point.y * height, radius, 0, Math.PI * 2);
  ctx.lineWidth = radius / 3;
  ctx.strokeStyle = "white";
  ctx.stroke();
  ctx.lineWidth = radius / 5;
  ctx.strokeStyle = "#d10b32";
  ctx.stroke();
}

export function ImageMarker() {
  const dialog = useRef<HTMLDialogElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const [file, setFile] = useState<File>();
  const [image, setImage] = useState<HTMLImageElement>();
  const [point, setPoint] = useState<Point>({ x: 0.5, y: 0.5 });
  const [notice, setNotice] = useState("");

  useEffect(() => {
    if (!file) return;
    const url = URL.createObjectURL(file);
    const preview = new Image();
    preview.onload = () => {
      if (preview.naturalWidth * preview.naturalHeight > 24_000_000) {
        setNotice("Choose an image under 24 megapixels.");
        return;
      }
      setImage(preview);
    };
    preview.onerror = () => setNotice("Could not read this image.");
    preview.src = url;
    return () => {
      preview.onload = preview.onerror = null;
      URL.revokeObjectURL(url);
    };
  }, [file]);

  useEffect(() => {
    if (canvas.current && image) draw(canvas.current, image, point);
  }, [image, point]);

  function move(x: number, y: number) {
    setPoint({ x: Math.max(0, Math.min(1, x)), y: Math.max(0, Math.min(1, y)) });
    setNotice("");
  }

  async function exportImage(copy: boolean) {
    const target = canvas.current;
    if (!target) return;
    if (copy && (!navigator.clipboard?.write || !window.ClipboardItem)) {
      setNotice("Copy unavailable. Save the PNG and drop it into chat.");
      return;
    }
    try {
      const png = new Promise<Blob>((resolve, reject) =>
        target.toBlob(blob => blob ? resolve(blob) : reject()),
      );
      if (!copy) {
        const blob = await png;
        if (canvas.current !== target) return;
        const link = document.createElement("a");
        link.download = "marked.png";
        link.href = URL.createObjectURL(blob);
        try {
          link.click();
          setNotice("Download requested.");
        } finally {
          // Allow the browser to start reading the download before releasing it.
          setTimeout(() => URL.revokeObjectURL(link.href), 1000);
        }
        return;
      }
      await navigator.clipboard.write([new ClipboardItem({ "image/png": png })]);
      if (canvas.current === target) setNotice("Copied. Paste into chat and add your question.");
    } catch {
      if (canvas.current === target) setNotice(copy
        ? "Copy unavailable. Save the PNG and drop it into chat."
        : "Could not save this image. Try a smaller image.");
    }
  }

  return (
    <>
      <Button outlined size="sm" onClick={() => dialog.current?.showModal()}>Mark an image</Button>
      <dialog ref={dialog} aria-label="Mark an image"
        className="m-auto w-[min(94vw,48rem)] bg-background p-5 text-foreground backdrop:bg-black/60"
        onClose={() => {
          setFile(undefined);
          setImage(undefined);
          move(0.5, 0.5);
        }}>
        <div className="grid gap-4">
          <p>Choose an image, then tap a detail or move the ring with the arrow keys. The image stays local until you share it.</p>
          <input type="file" aria-label="Choose image" accept="image/png,image/jpeg,image/webp"
            className="min-w-0" onChange={event => {
              const next = event.target.files?.[0];
              if (!next) return;
              event.target.value = "";
              setImage(undefined);
              setFile(undefined);
              move(0.5, 0.5);
              if (!["image/png", "image/jpeg", "image/webp"].includes(next.type) || next.size > 25 * 1024 ** 2) {
                setNotice("Choose a PNG, JPEG or WebP up to 25 MB.");
                return;
              }
              setFile(next);
            }} />
          {image && (
            <canvas ref={canvas} width={image.naturalWidth} height={image.naturalHeight}
              className="mx-auto max-h-[50dvh] max-w-full cursor-crosshair focus-visible:outline"
              tabIndex={0} aria-label="Image detail marker"
              onClick={event => {
                const bounds = event.currentTarget.getBoundingClientRect();
                move((event.clientX - bounds.left) / bounds.width, (event.clientY - bounds.top) / bounds.height);
              }}
              onKeyDown={event => {
                const delta = arrows[event.key];
                if (!delta) return;
                event.preventDefault();
                move(point.x + delta.x / 100, point.y + delta.y / 100);
              }} />
          )}
          <p role="status">{notice}</p>
          <div className="flex flex-wrap justify-end gap-2">
            <Button ghost onClick={() => dialog.current?.close()}>Close</Button>
            <Button outlined disabled={!image} onClick={() => exportImage(false)}>Save PNG</Button>
            <Button disabled={!image} onClick={() => exportImage(true)}>Copy image</Button>
          </div>
        </div>
      </dialog>
    </>
  );
}
