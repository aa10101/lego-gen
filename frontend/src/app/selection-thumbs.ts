import {
  Component, ElementRef, OnDestroy, afterNextRender, computed, effect, input, signal, viewChild,
} from '@angular/core';
import * as THREE from 'three';
import { STLLoader } from 'three/examples/jsm/loaders/STLLoader.js';
import { API } from './api';
import { Params, SetItem } from './model';

const THUMB_PX = 76; // tile size incl. caption is a bit larger
const GAP_PX = 6;
const MAX_ROWS = 2; // "if they fit": at most two rows in the details area
const FETCH_TIMEOUT_MS = 20_000;
const DEBOUNCE_MS = 500;

type Thumb = { state: 'loading' } | { state: 'ok'; url: string; photo: boolean } | { state: 'none' };

/**
 * Pictures of the selected set items (selection order, primary first) in the details area.
 * Each picture is the item's own model rendered small; read-only items whose LDraw STL is not
 * in the DB show the lego.com photo instead. Only DB-cached data is used (never scraping),
 * and only the thumbnails that fit are loaded.
 */
@Component({
  selector: 'app-selection-thumbs',
  template: `
    <div class="strip" #box>
      @for (it of visible(); track it.id; let i = $index) {
        @let t = thumbs()[keyOf(it)];
        <figure [class.primary]="i === 0" [title]="it.name + ' ×' + it.quantity">
          @if (t?.state === 'ok') {
            <img [src]="$any(t).url" [alt]="it.name" [class.photo]="$any(t).photo" />
          } @else if (t?.state === 'none') {
            <div class="ph">no picture yet</div>
          } @else {
            <div class="ph">…</div>
          }
          @if (it.kind === 'stl') { <span class="lock">🔒</span> }
          <figcaption>{{ short(it) }}</figcaption>
        </figure>
      }
      @if (hidden() > 0) {
        <div class="more" [title]="hidden() + ' more selected item(s) do not fit'">+{{ hidden() }} more</div>
      }
    </div>
  `,
  styles: `
    .strip { display: flex; flex-wrap: wrap; gap: ${GAP_PX}px; margin: 4px 0 8px; }
    figure { position: relative; margin: 0; width: ${THUMB_PX}px; border: 2px solid #cfe4f7; border-radius: 4px;
      background: #20232a; overflow: hidden; }
    figure.primary { border-color: #2f74b5; }
    img { display: block; width: 100%; height: ${THUMB_PX - 4}px; object-fit: contain; }
    img.photo { background: #fff; }
    .ph { height: ${THUMB_PX - 4}px; display: flex; align-items: center; justify-content: center; text-align: center;
      color: #9aa; font-size: 10px; padding: 2px; }
    .lock { position: absolute; top: 2px; right: 3px; font-size: 10px; }
    figcaption { font-size: 9px; color: #fff; background: #2b3a44; padding: 1px 3px; white-space: nowrap;
      overflow: hidden; text-overflow: ellipsis; }
    .more { width: ${THUMB_PX}px; display: flex; align-items: center; justify-content: center; border: 2px dashed #b9c4cc;
      border-radius: 4px; color: #567; font-size: 12px; min-height: ${THUMB_PX + 10}px; }
  `,
})
export class SelectionThumbs implements OnDestroy {
  readonly items = input.required<SetItem[]>();
  readonly defaults = input<Params>({});

  private readonly box = viewChild<ElementRef<HTMLDivElement>>('box');
  private readonly width = signal(300);
  protected readonly thumbs = signal<Record<string, Thumb>>({});

  /** How many tiles fit in MAX_ROWS rows of the current width. */
  private readonly capacity = computed(() =>
    Math.max(1, Math.floor((this.width() + GAP_PX) / (THUMB_PX + GAP_PX))) * MAX_ROWS);
  protected readonly visible = computed(() => {
    const all = this.items();
    const cap = this.capacity();
    return all.length <= cap ? all : all.slice(0, cap - 1); // keep one tile for "+N more"
  });
  protected readonly hidden = computed(() => this.items().length - this.visible().length);

  private resizeObs?: ResizeObserver;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private renderer: THREE.WebGLRenderer | null = null;

  constructor() {
    afterNextRender(() => {
      const el = this.box()?.nativeElement;
      if (!el) return;
      this.width.set(el.clientWidth);
      this.resizeObs = new ResizeObserver(() => this.width.set(el.clientWidth));
      this.resizeObs.observe(el);
    });
    // load pictures for the visible items, after edits have settled
    effect(() => {
      const items = this.visible();
      this.defaults();
      if (this.timer) clearTimeout(this.timer);
      this.timer = setTimeout(() => this.load(items), DEBOUNCE_MS);
    });
  }

  ngOnDestroy() {
    this.resizeObs?.disconnect();
    if (this.timer) clearTimeout(this.timer);
    this.renderer?.dispose();
    this.renderer?.forceContextLoss();
  }

  protected short(it: SetItem) {
    return it.partId ? `${it.partId} ×${it.quantity}` : `${it.name} ×${it.quantity}`;
  }

  /** Same item geometry -> same key: parametric items by their parameters, meshes by part id. */
  protected keyOf(it: SetItem) {
    if (it.kind === 'stl') return `stl:${it.partId}`;
    const p = { ...this.defaults(), ...it.params };
    return `p:${it.partId ?? ''}:${JSON.stringify(Object.keys(p).sort().map((k) => [k, p[k]]))}`;
  }

  private async load(items: SetItem[]) {
    for (const it of items) {
      const key = this.keyOf(it);
      if (this.thumbs()[key]) continue; // cached or in progress
      this.set(key, { state: 'loading' });
      try {
        this.set(key, await this.picture(it));
      } catch {
        this.set(key, { state: 'none' });
      }
    }
  }

  private set(key: string, t: Thumb) {
    this.thumbs.update((m) => ({ ...m, [key]: t }));
  }

  private async picture(it: SetItem): Promise<Thumb> {
    if (it.kind === 'parametric') {
      const q = it.partId ? `?part_id=${encodeURIComponent(it.partId)}` : '';
      const buf = await this.fetchBuf(`${API}/api/brick.stl${q}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...this.defaults(), ...it.params }),
      });
      return buf ? { state: 'ok', url: this.render(buf), photo: false } : { state: 'none' };
    }
    if (!it.partId) return { state: 'none' };
    const id = encodeURIComponent(it.partId);
    const stl = await this.fetchBuf(`${API}/api/ldraw/${id}.stl?cached_only=true`);
    if (stl) return { state: 'ok', url: this.render(stl), photo: false };
    const info = await this.fetchBuf(`${API}/api/lego-parts/${id}?cached_only=true`);
    const imageUrl = info ? JSON.parse(new TextDecoder().decode(info)).image_url : null;
    return imageUrl ? { state: 'ok', url: API + imageUrl, photo: true } : { state: 'none' };
  }

  /** Plain fetch (not the app's HttpClient): expected 404s must not show up as errors in the activity log. */
  private async fetchBuf(url: string, init: RequestInit = {}): Promise<ArrayBuffer | null> {
    const ctl = new AbortController();
    const t = setTimeout(() => ctl.abort(), FETCH_TIMEOUT_MS);
    try {
      const r = await fetch(url, { ...init, signal: ctl.signal });
      return r.ok ? await r.arrayBuffer() : null;
    } finally {
      clearTimeout(t);
    }
  }

  /** Render an STL into a small PNG (data URL) with the viewer's look. */
  private render(buf: ArrayBuffer): string {
    const size = THUMB_PX * 2; // 2x for sharpness
    if (!this.renderer) {
      this.renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true, alpha: false });
      this.renderer.setSize(size, size, false);
    }
    const scene = new THREE.Scene();
    scene.background = new THREE.Color(0x20232a);
    scene.add(new THREE.HemisphereLight(0xffffff, 0x444455, 1.2));
    const light = new THREE.DirectionalLight(0xffffff, 2);
    light.position.set(30, -40, 60);
    scene.add(light);
    const geo = new STLLoader().parse(buf);
    geo.computeVertexNormals();
    const mat = new THREE.MeshStandardMaterial({ color: 0xd32f2f, roughness: 0.45 });
    const mesh = new THREE.Mesh(geo, mat);
    scene.add(mesh);
    const box = new THREE.Box3().setFromObject(mesh);
    const center = box.getCenter(new THREE.Vector3());
    const dist = Math.max(box.getSize(new THREE.Vector3()).length(), 10) * 1.5;
    const cam = new THREE.PerspectiveCamera(40, 1, dist / 100, dist * 20);
    cam.up.set(0, 0, 1);
    cam.position.copy(center).add(new THREE.Vector3(0.6, -0.8, 0.55).normalize().multiplyScalar(dist));
    cam.lookAt(center);
    this.renderer.render(scene, cam);
    const url = this.renderer.domElement.toDataURL('image/png');
    geo.dispose();
    mat.dispose();
    return url;
  }
}
