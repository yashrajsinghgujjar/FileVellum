(() => {
  const MODEL_URL = '/static/bg-remover/u2netp.onnx';
  const INPUT_SIZE = 320;
  const MAX_SIDE = 1280;
  let sessionPromise = null;

  async function getSession() {
    if (!window.ort) {
      throw new Error('ONNX Runtime Web failed to load.');
    }
    if (!sessionPromise) {
      if (window.ort.env && window.ort.env.wasm) {
        window.ort.env.wasm.wasmPaths = {
          mjs: '/static/bg-remover/ort-wasm-simd-threaded.mjs',
          wasm: '/static/bg-remover/ort-wasm-simd-threaded.wasm'
        };
        const canThread = typeof SharedArrayBuffer !== 'undefined' && Boolean(window.crossOriginIsolated);
        window.ort.env.wasm.numThreads = canThread ? Math.min(4, navigator.hardwareConcurrency || 2) : 1;
        window.ort.env.wasm.simd = true;
        window.ort.env.wasm.proxy = false;
      }

      const createWithEp = (ep) => window.ort.InferenceSession.create(MODEL_URL, {
        executionProviders: [ep],
        graphOptimizationLevel: 'all'
      });

      sessionPromise = (async () => {
        try {
          if (navigator.gpu && window.ort.env?.webgpu) {
            return await createWithEp('webgpu');
          }
        } catch (_) {
          // Fallback to WASM if WebGPU is unavailable
        }
        try {
          return await createWithEp('wasm');
        } catch (_) {
          if (window.ort.env && window.ort.env.wasm) {
            window.ort.env.wasm.simd = false;
            window.ort.env.wasm.numThreads = 1;
          }
          return await createWithEp('wasm');
        }
      })();
    }
    return sessionPromise;
  }

  function loadImage(file) {
    return new Promise((resolve, reject) => {
      const url = URL.createObjectURL(file);
      const img = new Image();
      img.onload = () => {
        URL.revokeObjectURL(url);
        resolve(img);
      };
      img.onerror = () => {
        URL.revokeObjectURL(url);
        reject(new Error('Failed to load the selected image.'));
      };
      img.src = url;
    });
  }

  function prepareCanvas(img) {
    let { width, height } = img;
    if (width > MAX_SIDE || height > MAX_SIDE) {
      if (width >= height) {
        height = Math.max(1, Math.round((height * MAX_SIDE) / width));
        width = MAX_SIDE;
      } else {
        width = Math.max(1, Math.round((width * MAX_SIDE) / height));
        height = MAX_SIDE;
      }
    }
    const canvas = document.createElement('canvas');
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext('2d', { willReadFrequently: true });
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = 'high';
    ctx.drawImage(img, 0, 0, width, height);
    return { canvas, ctx, width, height };
  }

  function toTensor(sourceCanvas) {
    const tmp = document.createElement('canvas');
    tmp.width = INPUT_SIZE;
    tmp.height = INPUT_SIZE;
    const tctx = tmp.getContext('2d', { willReadFrequently: true });
    tctx.imageSmoothingEnabled = true;
    tctx.imageSmoothingQuality = 'high';
    tctx.drawImage(sourceCanvas, 0, 0, INPUT_SIZE, INPUT_SIZE);
    const { data } = tctx.getImageData(0, 0, INPUT_SIZE, INPUT_SIZE);

    const area = INPUT_SIZE * INPUT_SIZE;
    const input = new Float32Array(3 * area);
    const mean = [0.485, 0.456, 0.406];
    const std = [0.229, 0.224, 0.225];

    for (let i = 0; i < area; i++) {
      const p = i * 4;
      input[i] = (data[p] / 255 - mean[0]) / std[0];
      input[area + i] = (data[p + 1] / 255 - mean[1]) / std[1];
      input[2 * area + i] = (data[p + 2] / 255 - mean[2]) / std[2];
    }

    return new window.ort.Tensor('float32', input, [1, 3, INPUT_SIZE, INPUT_SIZE]);
  }

  function cleanMaskValues(raw, count) {
    let min = Infinity;
    let max = -Infinity;
    for (let i = 0; i < count; i++) {
      const v = raw[i];
      if (v < min) min = v;
      if (v > max) max = v;
    }
    const diff = max - min;
    const out = new Uint8ClampedArray(count * 4);
    if (diff < 1e-6) {
      return out;
    }

    const lowCut = 0.22;
    const highCut = 0.78;
    for (let i = 0; i < count; i++) {
      let norm = (raw[i] - min) / diff;
      if (norm <= lowCut) {
        norm = 0;
      } else if (norm >= highCut) {
        norm = 1;
      } else {
        const t = (norm - lowCut) / (highCut - lowCut);
        norm = t * t * (3 - 2 * t);
      }
      const alpha = Math.round(norm * 255);
      const idx = i * 4;
      out[idx] = 255;
      out[idx + 1] = 255;
      out[idx + 2] = 255;
      out[idx + 3] = alpha;
    }
    return out;
  }

  function applyMask(work, maskTensor) {
    const dims = maskTensor.dims;
    const mh = dims[dims.length - 2];
    const mw = dims[dims.length - 1];
    const count = mw * mh;
    const raw = maskTensor.data;

    const maskCanvas = document.createElement('canvas');
    maskCanvas.width = mw;
    maskCanvas.height = mh;
    const mctx = maskCanvas.getContext('2d');
    mctx.putImageData(new ImageData(cleanMaskValues(raw, count), mw, mh), 0, 0);

    const fullMask = document.createElement('canvas');
    fullMask.width = work.width;
    fullMask.height = work.height;
    const fctx = fullMask.getContext('2d', { willReadFrequently: true });
    fctx.imageSmoothingEnabled = true;
    fctx.imageSmoothingQuality = 'high';
    fctx.filter = 'blur(1px)';
    fctx.drawImage(maskCanvas, 0, 0, work.width, work.height);
    fctx.filter = 'none';

    const alphaData = fctx.getImageData(0, 0, work.width, work.height).data;
    const target = work.ctx.getImageData(0, 0, work.width, work.height);
    const px = target.data;

    for (let i = 0; i < px.length; i += 4) {
      let a = alphaData[i + 3];
      if (a < 8) {
        px[i] = 0;
        px[i + 1] = 0;
        px[i + 2] = 0;
        px[i + 3] = 0;
        continue;
      }
      if (a < 245) {
        const factor = a / 255;
        px[i] = Math.round(px[i] * factor);
        px[i + 1] = Math.round(px[i + 1] * factor);
        px[i + 2] = Math.round(px[i + 2] * factor);
      }
      px[i + 3] = a;
    }

    work.ctx.putImageData(target, 0, 0);
  }

  window.FileVellumBgRemover = {
    async removeBackground(file) {
      const session = await getSession();
      const img = await loadImage(file);
      const work = prepareCanvas(img);
      const tensor = toTensor(work.canvas);

      const output = await session.run({ [session.inputNames[0]]: tensor });
      applyMask(work, output[session.outputNames[0]]);
      tensor.dispose?.();

      return new Promise((resolve, reject) => {
        work.canvas.toBlob((blob) => {
          if (!blob) return reject(new Error('Failed to generate PNG output.'));
          resolve(blob);
        }, 'image/png');
      });
    }
  };
})();
