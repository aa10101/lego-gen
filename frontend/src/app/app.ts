import { AfterViewInit, Component, ElementRef, OnDestroy, ViewChild, computed, inject, signal } from '@angular/core';
import { HttpClient, HttpResponse } from '@angular/common/http';
import { Subscription } from 'rxjs';
import { FormsModule } from '@angular/forms';
import * as THREE from 'three';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
import { STLLoader } from 'three/examples/jsm/loaders/STLLoader.js';
import { API } from './api';
import { ActivityPanel } from './activity-panel';
import { errorDetail } from './activity.interceptor';
import { ClientLogService } from './client-log.service';
import { clickSelect, fieldState } from './selection';
import { Params, SetItem } from './model';
import { SelectionThumbs } from './selection-thumbs';
import { ExportPanel } from './export-panel';


interface LegoSet {
  version: 2;
  name: string;
  items: SetItem[];
}

const MAX_QUANTITY = 999;

interface BagInfo { id: string; label: string; parts: number; }
interface LegoSetLookup { number: string; name: string; url: string; bags: BagInfo[]; }
interface BagPart { part_id: string; color_id: number; color: string; name: string; quantity: number; params: Params | null; }
interface LegoPartInfo { design_id: string; element_id: string; name: string; category: string | null; subcategory: string | null; image_url: string | null; images: string[]; url: string; source: 'db' | 'live'; saved_at: string; }
/** Where the STL on screen came from. */
interface StlOrigin { kind: 'LDraw' | 'Parametric' | 'Image-based'; source: 'db' | 'live'; savedAt: string | null; }
/** Result of the image-based reconstruction (edge detection -> features -> parametric STL). */
interface ImageModel {
  part_id: string;
  detected: Params;
  /** full BrickParams used for the STL (detected values + defaults); makes the item editable */
  params: Params;
  features: { top_studs: number; top_studs_hollow: boolean; side_studs: number; side_studs_hollow: boolean };
  measurements: Record<string, unknown>;
  notes: string[];
  photo: string;
  edges_image: string;
  detect_image: string;
  stl_url: string;
  source: 'db' | 'live';
  saved_at: string;
}

interface Field {
  key: string;
  label: string;
  step: number;
  min?: number;
}

@Component({
  selector: 'app-root',
  imports: [FormsModule, ActivityPanel, SelectionThumbs, ExportPanel],
  styleUrl: './app.css',
  templateUrl: './app.html',
})
export class App implements AfterViewInit, OnDestroy {
  private http = inject(HttpClient);
  private clientLog = inject(ClientLogService);
  protected readonly api = API;
  @ViewChild('viewport', { static: true }) viewport!: ElementRef<HTMLDivElement>;

  readonly sizeFields: Field[] = [
    { key: 'studs_x', label: 'Studs X', step: 1, min: 1 },
    { key: 'studs_y', label: 'Studs Y', step: 1, min: 1 },
    { key: 'plates_high', label: 'Height (plates, 3 = brick)', step: 1, min: 1 },
  ];
  readonly printFields: Field[] = [
    { key: 'clearance', label: 'Outer clearance / side (mm)', step: 0.01, min: 0 },
    { key: 'stud_clearance', label: 'Stud radius clearance (mm)', step: 0.01, min: 0 },
    { key: 'tube_clearance', label: 'Tube radius clearance (mm)', step: 0.01, min: 0 },
    { key: 'wall_clearance', label: 'Wall compensation (mm)', step: 0.01, min: 0 },
  ];
  readonly dimFields: Field[] = [
    { key: 'pitch', label: 'Stud pitch (mm)', step: 0.1 },
    { key: 'plate_height', label: 'Plate height (mm)', step: 0.1 },
    { key: 'stud_diameter', label: 'Stud diameter (mm)', step: 0.1 },
    { key: 'stud_height', label: 'Stud height (mm)', step: 0.1 },
    { key: 'wall_thickness', label: 'Wall thickness (mm)', step: 0.1 },
    { key: 'top_thickness', label: 'Top thickness (mm)', step: 0.1 },
    { key: 'tube_outer_diameter', label: 'Tube outer diameter (mm)', step: 0.01 },
    { key: 'post_diameter', label: 'Center post diameter (mm)', step: 0.1 },
    { key: 'stud_hole_diameter', label: 'Stud hole diameter (mm, 0 = solid)', step: 0.1, min: 0 },
  ];

  /** Parameters of the parametric preview shown from the Import tab. */
  params: Params = {};
  readonly setName = signal('My set');
  readonly items = signal<SetItem[]>([]);

  // ---- left panel ----
  readonly tab = signal<'set' | 'import' | 'export'>('set');
  /** Selected set items in the order they were selected; [0] is the primary item. */
  readonly selection = signal<string[]>([]);
  readonly primaryId = computed(() => this.selection()[0] ?? null);
  /** Selected items in selection order (not list order). */
  readonly selectedItems = computed(() => {
    const byId = new Map(this.items().map((i) => [i.id, i]));
    return this.selection().map((id) => byId.get(id)).filter((i): i is SetItem => !!i);
  });
  readonly editableSelected = computed(() => this.selectedItems().filter((i) => !this.isReadOnly(i)));
  readonly readOnlySelectedCount = computed(() => this.selectedItems().length - this.editableSelected().length);
  /** Height of the set list above the splitter (px), remembered in localStorage. */
  readonly listHeight = signal(Number(localStorage.getItem('lego.listHeight')) || 260);

  readonly loading = signal(false);
  readonly error = signal('');
  private stlBlob: Blob | null = null;
  private defaults: Params = {};
  /** Default BrickParams from the backend, for components (thumbnails). */
  readonly defaultsSig = signal<Params>({});

  private renderer!: THREE.WebGLRenderer;
  private scene = new THREE.Scene();
  private camera = new THREE.PerspectiveCamera(40, 1, 0.1, 1000);
  private controls!: OrbitControls;
  /** What the viewer shows: the loaded STL mesh, or the error model. */
  private mesh: THREE.Object3D | null = null;
  /** Set when the last STL load failed; the viewer then shows the error model + this message. */
  readonly stlError = signal('');
  readonly stlReady = signal(false);
  private raf = 0;
  private resizeObs!: ResizeObserver;

  ngAfterViewInit() {
    const el = this.viewport.nativeElement;
    this.renderer = new THREE.WebGLRenderer({ antialias: true });
    this.renderer.setPixelRatio(window.devicePixelRatio);
    el.appendChild(this.renderer.domElement);
    this.scene.background = new THREE.Color(0x20232a);
    this.scene.add(new THREE.HemisphereLight(0xffffff, 0x444455, 1.2));
    const dir = new THREE.DirectionalLight(0xffffff, 2);
    dir.position.set(30, -40, 60);
    this.scene.add(dir);
    this.scene.add(new THREE.GridHelper(120, 15, 0x555555, 0x333333).rotateX(Math.PI / 2));

    this.camera.up.set(0, 0, 1); // Z up, matches CAD orientation
    this.camera.position.set(40, -50, 35);
    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.enableDamping = true;

    this.resizeObs = new ResizeObserver(() => this.resize());
    this.resizeObs.observe(el);
    this.resize();
    const loop = () => {
      this.raf = requestAnimationFrame(loop);
      this.controls.update();
      this.renderer.render(this.scene, this.camera);
    };
    loop();

    this.http.get<Params>(`${API}/api/defaults`).subscribe({
      next: (d) => {
        this.defaults = { ...d };
        this.defaultsSig.set({ ...d });
        this.params = { ...d };
      },
      error: () => this.error.set('Cannot reach backend at ' + API),
    });
  }

  ngOnDestroy() {
    cancelAnimationFrame(this.raf);
    this.resizeObs?.disconnect();
    this.renderer?.dispose();
  }

  private resize() {
    const el = this.viewport.nativeElement;
    const w = el.clientWidth, h = el.clientHeight;
    if (!w || !h) return;
    this.renderer.setSize(w, h);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
  }

  /** Parametric STL. With a part id the backend stores it in / serves it from the DB. */
  generate(p: Params = this.params, partId: string | null = null) {
    this.clearModel();
    this.stlOrigin.set(null);
    this.loading.set(true);
    this.error.set('');
    const q = partId ? `?part_id=${encodeURIComponent(partId)}${this.refresh ? '&refresh=true' : ''}` : '';
    this.stlSub?.unsubscribe(); // a newer request replaces whatever is still loading
    this.stlSub = this.http.post(`${API}/api/brick.stl${q}`, p, { responseType: 'arraybuffer', observe: 'response' }).subscribe({
      next: (res) => {
        const buf = res.body!;
        this.stlBlob = new Blob([buf], { type: 'model/stl' });
        if (partId) this.stlOrigin.set(this.originFrom(res, 'Parametric'));
        this.showGeometry(new STLLoader().parse(buf));
        this.loading.set(false);
      },
      error: (e) => {
        this.loading.set(false);
        this.showErrorModel('Parametric STL', errorDetail(e, 'generation failed'));
      },
    });
  }

  private removeMesh() {
    if (!this.mesh) return;
    this.scene.remove(this.mesh);
    this.mesh.traverse((o) => {
      const m = o as THREE.Mesh;
      m.geometry?.dispose();
      (m.material as THREE.Material | undefined)?.dispose?.();
    });
    this.mesh = null;
  }

  /** Remove whatever is on screen and its download (called when a new item starts loading). */
  private clearModel() {
    this.removeMesh();
    this.stlBlob = null;
    this.stlName = null;
    this.stlReady.set(false);
    this.stlError.set('');
  }

  /** Show a loaded STL (callers set stlBlob / stlName before). */
  private showGeometry(geo: THREE.BufferGeometry) {
    this.removeMesh();
    this.stlError.set('');
    geo.computeVertexNormals();
    this.mesh = new THREE.Mesh(
      geo,
      new THREE.MeshStandardMaterial({ color: 0xd32f2f, roughness: 0.45, metalness: 0.0 }),
    );
    this.scene.add(this.mesh);
    this.stlReady.set(true);
    this.frame(new THREE.Box3().setFromObject(this.mesh));
  }

  /**
   * Failed STL load: show an "error STL" (grey slab with a red X) and the reason, so the
   * previous item is never left on screen looking like the result.
   */
  private showErrorModel(what: string, reason: string) {
    this.clearModel();
    this.stlOrigin.set(null);
    const g = new THREE.Group();
    const slab = new THREE.Mesh(new THREE.BoxGeometry(24, 24, 3), new THREE.MeshStandardMaterial({ color: 0x555b66 }));
    slab.position.z = 1.5;
    g.add(slab);
    const red = new THREE.MeshStandardMaterial({ color: 0xe53935, emissive: 0x5a0000 });
    for (const angle of [Math.PI / 4, -Math.PI / 4]) {
      const bar = new THREE.Mesh(new THREE.BoxGeometry(30, 4, 4), red);
      bar.rotation.z = angle;
      bar.position.z = 5;
      g.add(bar);
    }
    this.mesh = g;
    this.scene.add(g);
    this.frame(new THREE.Box3().setFromObject(g));
    const msg = `${what} failed: ${reason}`;
    this.stlError.set(msg);
    this.error.set(msg);
    this.clientLog.warn(msg);
  }

  /** "Same scale for all items": keep the zoom level (and view angle) when switching items. */
  sameScale = false;

  /**
   * Aim the camera at a newly shown object.
   * - normal: zoom so the whole object fills the view, whatever its size;
   * - same scale: keep the current camera distance and angle and only move to the new
   *   object, so items of different sizes appear at their true relative size.
   */
  private frame(box: THREE.Box3) {
    const center = box.getCenter(new THREE.Vector3());
    let offset: THREE.Vector3;
    if (this.sameScale) {
      offset = this.camera.position.clone().sub(this.controls.target);
    } else {
      const size = box.getSize(new THREE.Vector3()).length();
      offset = new THREE.Vector3(0.6, -0.8, 0.55).normalize().multiplyScalar(Math.max(size, 10) * 1.6);
    }
    const dist = offset.length();
    this.controls.target.copy(center);
    this.camera.position.copy(center).add(offset);
    this.camera.near = dist / 100;
    this.camera.far = dist * 20;
    this.camera.updateProjectionMatrix();
    this.controls.update();
  }

  /** Unticking "same scale" fits the current item again. */
  onSameScaleChange() {
    if (!this.sameScale && this.mesh) this.frame(new THREE.Box3().setFromObject(this.mesh));
  }

  // ---- Import from brickbaginventory.com ----
  legoSetNumber = '21349';
  /** When set, part info / STL lookups bypass the DB, re-scrape the sites and update the DB. */
  refresh = false;
  readonly stlOrigin = signal<StlOrigin | null>(null);

  private refreshQuery() {
    return this.refresh ? '?refresh=true' : '';
  }

  private originFrom(res: HttpResponse<unknown>, kind: StlOrigin['kind']): StlOrigin {
    return {
      kind,
      source: res.headers.get('X-Source') === 'db' ? 'db' : 'live',
      savedAt: res.headers.get('X-Saved-At'),
    };
  }

  /** ISO timestamp -> local short date/time */
  savedLabel(iso: string | null): string {
    if (!iso) return '';
    const d = new Date(iso);
    return isNaN(+d) ? iso : d.toLocaleString(undefined, { dateStyle: 'short', timeStyle: 'short' });
  }
  readonly legoSet = signal<LegoSetLookup | null>(null);
  readonly bagLabel = signal('');
  readonly bagParts = signal<BagPart[]>([]);
  readonly importBusy = signal(false);
  readonly importError = signal('');

  findLegoSet() {
    const n = this.legoSetNumber.trim();
    if (!n) return;
    this.importBusy.set(true);
    this.importError.set('');
    this.legoSet.set(null);
    this.bagParts.set([]);
    this.bagLabel.set('');
    this.http.get<LegoSetLookup>(`${API}/api/lego-sets/${encodeURIComponent(n)}`).subscribe({
      next: (s) => {
        this.legoSet.set(s);
        this.importBusy.set(false);
      },
      error: (e) => this.importFail(e),
    });
  }

  selectBag(label: string) {
    this.bagLabel.set(label);
    this.bagParts.set([]);
    this.partSelection.set([]);
    const s = this.legoSet();
    if (!s || !label) return;
    this.importBusy.set(true);
    this.importError.set('');
    this.http
      .get<{ parts: BagPart[] }>(`${API}/api/lego-sets/${s.number}/bags/${encodeURIComponent(label)}`)
      .subscribe({
        next: (r) => {
          this.bagParts.set(r.parts);
          this.importBusy.set(false);
        },
        error: (e) => this.importFail(e),
      });
  }

  readonly selectedPart = signal<BagPart | null>(null);
  readonly legoInfo = signal<LegoPartInfo | null>(null);
  readonly legoInfoBusy = signal(false);
  readonly legoInfoError = signal('');

  get supportedCount() {
    return this.bagParts().filter((p) => p.params).length;
  }

  private stlSub?: Subscription;
  private infoSub?: Subscription;

  viewPart(p: BagPart) {
    this.infoSub?.unsubscribe(); // drop responses for the previously selected part
    this.selectedPart.set(p);
    this.imageModel.set(null);
    this.fallbackNote.set('');
    this.legoInfo.set(null);
    this.legoInfoError.set('');
    if (p.params) {
      this.params = { ...this.defaults, ...p.params };
    }
    this.showLdraw(p);
    this.legoInfoBusy.set(true);
    this.infoSub = this.http.get<LegoPartInfo>(`${API}/api/lego-parts/${encodeURIComponent(p.part_id)}${this.refreshQuery()}`).subscribe({
      next: (i) => {
        this.legoInfo.set(i);
        this.legoInfoBusy.set(false);
      },
      error: (e) => {
        this.legoInfoError.set(e?.error?.detail ?? 'lego.com lookup failed');
        this.legoInfoBusy.set(false);
      },
    });
  }

  readonly viewSource = signal<'ldraw' | 'parametric' | 'image'>('ldraw');
  readonly imageModel = signal<ImageModel | null>(null);
  readonly fallbackNote = signal('');

  /** Image-based reconstruction: lego.com photo -> edges -> detected features -> STL. */
  showImageModel(p: BagPart) {
    this.viewSource.set('image');
    this.clearModel();
    this.stlOrigin.set(null);
    this.imageModel.set(null);
    this.loading.set(true);
    this.error.set('');
    const q = new URLSearchParams({ name: p.name });
    if (this.refresh) q.set('refresh', 'true');
    this.stlSub?.unsubscribe();
    this.stlSub = this.http
      .get<ImageModel>(`${API}/api/image-model/${encodeURIComponent(p.part_id)}?${q}`)
      .subscribe({
        next: (m) => {
          this.imageModel.set(m);
          this.stlSub = this.http.get(`${API}${m.stl_url}`, { responseType: 'arraybuffer' }).subscribe({
            next: (buf) => {
              this.stlBlob = new Blob([buf], { type: 'model/stl' });
              this.stlName = `${p.part_id}_image.stl`;
              this.stlOrigin.set({ kind: 'Image-based', source: m.source, savedAt: m.saved_at });
              this.showGeometry(new STLLoader().parse(buf));
              this.loading.set(false);
            },
            error: (e) => {
              this.loading.set(false);
              this.showErrorModel('Image-based STL', errorDetail(e, 'could not be loaded'));
            },
          });
        },
        error: (e) => {
          this.loading.set(false);
          this.showErrorModel('Image-based reconstruction', errorDetail(e, 'failed'));
        },
      });
  }
  private stlName: string | null = null;

  showLdraw(p: BagPart) {
    this.viewSource.set('ldraw');
    this.clearModel();
    this.stlOrigin.set(null);
    this.loading.set(true);
    this.error.set('');
    const url = `${API}/api/ldraw/${encodeURIComponent(p.part_id)}.stl${this.refreshQuery()}`;
    this.stlSub?.unsubscribe();
    this.stlSub = this.http.get(url, { responseType: 'arraybuffer', observe: 'response' }).subscribe({
      next: (res) => {
        const buf = res.body!;
        this.stlBlob = new Blob([buf], { type: 'model/stl' });
        this.stlName = `${p.part_id}_ldraw.stl`;
        this.stlOrigin.set(this.originFrom(res, 'LDraw'));
        this.showGeometry(new STLLoader().parse(buf));
        this.loading.set(false);
      },
      error: (e) => {
        const msg = errorDetail(e, 'LDraw model not available');
        this.loading.set(false);
        if (/not in the LDraw library/i.test(msg)) {
          // R7.2: not every part has an LDraw model -> use the image-based reconstruction
          this.fallbackNote.set(`${msg}. Using the image-based reconstruction instead.`);
          this.showImageModel(p);
          return;
        }
        this.showErrorModel('LDraw STL', msg);
      },
    });
  }

  showParametric(p: BagPart) {
    if (!p.params) return;
    this.viewSource.set('parametric');
    this.params = { ...this.defaults, ...p.params };
    this.generate(this.params, p.part_id);
  }

  readonly setMessage = signal('');

  /** What "Add to set" would add for the part shown now (null when nothing valid is shown). */
  currentAddable(p: BagPart): { label: string; readOnly: boolean } | null {
    const src = this.viewSource();
    if (src === 'ldraw' && this.stlReady()) return { label: 'LDraw model', readOnly: true };
    if (src === 'image' && this.imageModel() && this.stlReady()) return { label: 'image-based model', readOnly: false };
    if (src === 'parametric' && p.params && this.stlReady()) return { label: 'parametric model', readOnly: false };
    return null;
  }

  /** Add the model shown in the viewer to the set, with the bag quantity. */
  addShownToSet(p: BagPart) {
    const src = this.viewSource();
    const base = { id: crypto.randomUUID(), name: this.itemNameFor(p), quantity: this.clampQty(p.quantity),
                   partId: p.part_id, color: p.color };
    let item: SetItem | null = null;
    if (src === 'ldraw' && this.stlReady()) {
      item = { ...base, kind: 'stl', origin: 'ldraw' };
    } else if (src === 'image' && this.imageModel()) {
      item = { ...base, kind: 'parametric', origin: 'image', params: { ...this.imageModel()!.params } };
    } else if (src === 'parametric' && p.params) {
      item = { ...base, kind: 'parametric', origin: 'name', params: { ...this.params } };
    }
    if (!item) return;
    this.items.update((l) => [...l, item!]);
    this.setMessage.set(`Added ${item.name} ×${item.quantity}${item.kind === 'stl' ? ' (read-only)' : ''}`);
  }

  /**
   * Add every part of the bag: editable parametric items where the name gives a definition,
   * otherwise a read-only reference to the LDraw model. Parts already in the set are skipped.
   */
  addAllToSet() {
    this.addPartsToSet(this.bagParts());
  }

  /** Bag table selection (row indexes in selection order); [0] is the part shown in the part card. */
  readonly partSelection = signal<number[]>([]);

  /** Click shows the part; Ctrl/Cmd+click adds it to (or removes it from) the selection. */
  onPartClick(p: BagPart, index: number, ev: MouseEvent) {
    const additive = ev.ctrlKey || ev.metaKey;
    this.partSelection.set(clickSelect(this.partSelection(), index, additive));
    if (!additive) {
      this.viewPart(p);
      return;
    }
    const first = this.partSelection()[0];
    const primary = first === undefined ? undefined : this.bagParts()[first];
    if (primary && primary !== this.selectedPart()) this.viewPart(primary); // part card follows the first selected
  }

  isPartSelected(index: number) {
    return this.partSelection().includes(index);
  }

  /** Add the selected bag parts (selection order), with the same rules as "Add all to set". */
  addSelectedToSet() {
    const parts = this.bagParts();
    this.addPartsToSet(this.partSelection().map((i) => parts[i]).filter((p): p is BagPart => !!p));
  }

  /**
   * Editable parametric items where the name gives a definition, otherwise a read-only
   * reference to the LDraw model. Parts already in the set (same id and color) are skipped.
   */
  private addPartsToSet(parts: BagPart[]) {
    const have = new Set(this.items().filter((i) => i.partId).map((i) => `${i.partId}|${i.color}`));
    let added = 0, skipped = 0;
    const next: SetItem[] = [];
    for (const p of parts) {
      if (have.has(`${p.part_id}|${p.color}`)) { skipped++; continue; }
      const base = { id: crypto.randomUUID(), name: this.itemNameFor(p), quantity: this.clampQty(p.quantity),
                     partId: p.part_id, color: p.color };
      next.push(p.params
        ? { ...base, kind: 'parametric', origin: 'name', params: { ...this.defaults, ...p.params } }
        : { ...base, kind: 'stl', origin: 'ldraw' });
      added++;
    }
    this.items.update((l) => [...l, ...next]);
    const ro = next.filter((i) => i.kind === 'stl').length;
    this.setMessage.set(`Added ${added} part(s) (${ro} read-only)` + (skipped ? `, skipped ${skipped} already in the set` : ''));
  }

  /** "3460 Plate 1 x 8 (Black)": a bag can hold the same part in several colors. */
  private itemNameFor(p: BagPart) {
    return `${p.part_id} ${p.name}${p.color ? ` (${p.color})` : ''}`;
  }

  private clampQty(q: unknown): number {
    const n = Math.round(Number(q));
    return Number.isFinite(n) ? Math.min(MAX_QUANTITY, Math.max(1, n)) : 1;
  }

  setQuantity(item: SetItem, value: unknown) {
    const quantity = this.clampQty(value);
    this.items.update((l) => l.map((i) => (i.id === item.id ? { ...i, quantity } : i)));
  }

  totalPieces() {
    return this.items().reduce((n, i) => n + i.quantity, 0);
  }

  isReadOnly(item: SetItem) {
    return item.kind === 'stl';
  }

  /** A bag-part shaped object for the STL loaders. */
  private partOf(item: SetItem): BagPart {
    return { part_id: item.partId ?? '', color_id: 0, color: item.color ?? '', name: item.name, quantity: item.quantity, params: null };
  }

  private importFail(e: any) {
    this.importError.set(e?.error?.detail ?? 'Lookup failed');
    this.importBusy.set(false);
  }

  downloadBagIds() {
    const s = this.legoSet();
    if (!s) return;
    const rows = ['part_id,color_id,color,name,quantity'].concat(
      this.bagParts().map((p) => [p.part_id, p.color_id, p.color, p.name, p.quantity].map((v) => `"${String(v).replace(/"/g, '""')}"`).join(',')),
    );
    this.downloadBlob(new Blob([rows.join('\n')], { type: 'text/csv' }), `lego-${s.number}-bag-${this.bagLabel()}.csv`);
  }

  // ---- Set management ----
  private defaultName(p: Params = this.params) {
    return `${p['studs_x']}x${p['studs_y']} ${Number(p['plates_high']) === 1 ? 'plate' : 'brick'}`;
  }

  /** "New brick": an editable 2x4 brick with the default print settings, selected for editing. */
  newBrick() {
    const params = { ...this.defaults };
    const item: SetItem = {
      id: crypto.randomUUID(), name: this.defaultName(params), kind: 'parametric', origin: 'editor', quantity: 1, params,
    };
    this.items.update((l) => [...l, item]);
    this.setSelection([item.id]);
    this.setMessage.set(`Added ${item.name}`);
  }

  // ---- selection (set list) ----

  isSelected(item: SetItem) {
    return this.selection().includes(item.id);
  }

  /** Click selects the item; Ctrl/Cmd+click adds it to (or removes it from) the selection. */
  onItemClick(item: SetItem, ev: MouseEvent) {
    this.setSelection(clickSelect(this.selection(), item.id, ev.ctrlKey || ev.metaKey));
  }

  /** Select all: list order, so the first item on the list becomes the primary one. */
  selectAll() {
    this.setSelection(this.items().map((i) => i.id));
  }

  unselectAll() {
    this.setSelection([]);
  }

  private setSelection(ids: string[]) {
    const before = this.primaryId();
    this.selection.set(ids);
    const primary = this.selectedItems()[0];
    if (primary && primary.id !== before) this.showItem(primary); // viewer follows the primary item
  }

  /** Show a set item in the viewer. */
  private showItem(item: SetItem) {
    if (item.kind === 'stl') {
      this.showLdraw(this.partOf(item)); // read-only mesh from the DB (falls back to the image model)
    } else {
      this.viewSource.set('parametric');
      this.generate({ ...this.defaults, ...item.params }, item.partId ?? null);
    }
  }

  remove(item: SetItem) {
    this.items.update((l) => l.filter((i) => i.id !== item.id));
    this.setSelection(this.selection().filter((id) => id !== item.id));
  }

  // ---- details editor: applies to all selected items ----

  private paramOf(item: SetItem, key: string): number | boolean | undefined {
    if (this.isReadOnly(item)) return undefined; // meshes have no parameters
    return item.params?.[key] ?? this.defaults[key];
  }

  /** Value shown for a parameter: from the first selected item (selection order). */
  fieldValue(key: string) {
    return fieldState(this.selectedItems(), (i) => this.paramOf(i, key)).value;
  }

  /** The selected items differ in this parameter (shown with a blue background). */
  isMixed(key: string) {
    return fieldState(this.selectedItems(), (i) => this.paramOf(i, key)).mixed;
  }

  /** Set a parameter on every selected editable item. */
  setField(key: string, value: unknown) {
    if (value === null || value === undefined || value === '') return; // empty input: keep values
    const v = typeof value === 'boolean' ? value : Number(value);
    if (typeof v === 'number' && !Number.isFinite(v)) return;
    const ids = new Set(this.editableSelected().map((i) => i.id));
    this.items.update((l) => l.map((i) => (ids.has(i.id) ? { ...i, params: { ...this.defaults, ...i.params, [key]: v } } : i)));
    this.schedulePreview();
  }

  qtyValue() {
    return fieldState(this.selectedItems(), (i) => i.quantity).value;
  }

  qtyMixed() {
    return fieldState(this.selectedItems(), (i) => i.quantity).mixed;
  }

  /** Quantity applies to all selected items, read-only ones included. */
  setSelectedQuantity(value: unknown) {
    if (value === null || value === undefined || value === '') return;
    const quantity = this.clampQty(value);
    const ids = new Set(this.selection());
    this.items.update((l) => l.map((i) => (ids.has(i.id) ? { ...i, quantity } : i)));
  }

  /** Name: only editable when a single item is selected. */
  renameSelected(name: string) {
    const item = this.selectedItems()[0];
    if (!item || this.selection().length !== 1) return;
    this.items.update((l) => l.map((i) => (i.id === item.id ? { ...i, name } : i)));
  }

  private previewTimer: ReturnType<typeof setTimeout> | null = null;

  /** Regenerate the primary item's preview shortly after the last change. */
  private schedulePreview() {
    if (this.previewTimer) clearTimeout(this.previewTimer);
    this.previewTimer = setTimeout(() => {
      this.previewTimer = null;
      const primary = this.selectedItems()[0];
      if (primary && !this.isReadOnly(primary)) this.showItem(primary);
    }, 400);
  }

  // ---- splitter between the set list and the details ----

  startResize(ev: PointerEvent) {
    ev.preventDefault();
    const startY = ev.clientY;
    const startH = this.listHeight();
    const panel = (ev.target as HTMLElement).closest('.set-tab') as HTMLElement | null;
    const maxH = Math.max(120, (panel?.clientHeight ?? 800) - 160);
    const move = (e: PointerEvent) => this.listHeight.set(Math.min(maxH, Math.max(80, startH + e.clientY - startY)));
    const up = () => {
      window.removeEventListener('pointermove', move);
      window.removeEventListener('pointerup', up);
      localStorage.setItem('lego.listHeight', String(this.listHeight()));
    };
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', up);
  }

  async saveSet() {
    const data: LegoSet = { version: 2, name: this.setName(), items: this.items() };
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
    const fileName = `${this.setName().trim().replace(/[\\/:*?"<>|]+/g, '_') || 'set'}.json`;
    const w = window as any;
    try {
      if (w.showSaveFilePicker) {
        const h = await w.showSaveFilePicker({
          suggestedName: fileName,
          types: [{ description: 'Lego set', accept: { 'application/json': ['.json'] } }],
        });
        const ws = await h.createWritable();
        await ws.write(blob);
        await ws.close();
      } else {
        this.downloadBlob(blob, fileName);
      }
    } catch (e: any) {
      if (e?.name !== 'AbortError') this.error.set('Saving set failed: ' + e);
    }
  }

  async loadSet(fallbackInput: HTMLInputElement) {
    const w = window as any;
    if (!w.showOpenFilePicker) {
      fallbackInput.click();
      return;
    }
    try {
      const [h] = await w.showOpenFilePicker({
        types: [{ description: 'Lego set', accept: { 'application/json': ['.json'] } }],
      });
      this.applySetJson(await (await h.getFile()).text());
    } catch (e: any) {
      if (e?.name !== 'AbortError') this.error.set('Loading set failed: ' + e);
    }
  }

  async loadSetFromInput(ev: Event) {
    const input = ev.target as HTMLInputElement;
    const file = input.files?.[0];
    if (file) this.applySetJson(await file.text());
    input.value = '';
  }

  private applySetJson(text: string) {
    try {
      const d = JSON.parse(text);
      if (!d || !Array.isArray(d.items)) throw new Error('not a set file');
      // version 1 files: every item was an editable brick ({type:'brick', params}) without quantity
      const items: SetItem[] = d.items.map((i: any): SetItem => {
        const stl = i.kind === 'stl' && typeof i.partId === 'string' && i.partId;
        return {
          id: crypto.randomUUID(),
          name: String(i.name ?? 'item'),
          kind: stl ? 'stl' : 'parametric',
          origin: ['editor', 'name', 'image', 'ldraw'].includes(i.origin) ? i.origin : stl ? 'ldraw' : 'editor',
          quantity: this.clampQty(i.quantity ?? 1),
          params: stl ? undefined : { ...(i.params ?? {}) },
          partId: typeof i.partId === 'string' ? i.partId : undefined,
          color: typeof i.color === 'string' ? i.color : undefined,
        };
      });
      this.setName.set(String(d.name ?? 'My set'));
      this.items.set(items);
      this.selection.set([]);
      this.error.set('');
      if (items.length) this.setSelection([items[0].id]);
    } catch (e) {
      this.error.set('Invalid set file: ' + e);
    }
  }

  private downloadBlob(blob: Blob, name: string) {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = name;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 10000);
  }

  download() {
    if (!this.stlBlob) return;
    this.downloadBlob(this.stlBlob, this.stlName ?? `brick_${this.params['studs_x']}x${this.params['studs_y']}_${this.params['plates_high']}p.stl`);
  }
}






