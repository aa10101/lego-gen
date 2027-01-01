import { Component, computed, inject, input, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { API } from './api';
import { ActivityService } from './activity.service';
import { ClientLogService } from './client-log.service';
import { SetItem } from './model';

interface LayoutPiece { item: number; name: string; plate: number; x: number; y: number; w: number; d: number; rotated: boolean; }
interface ExportStatus {
  id: string; state: 'running' | 'done' | 'error'; format: 'stl' | '3mf'; progress: string;
  done_items: number; total_items: number; errors: string[]; files: string[]; plates: number;
  layout: LayoutPiece[]; bed: [number, number]; result_name: string; result_size: number; seconds: number;
  notes: string[]; template: string;
}
/** Bambu Studio printer template (a project saved by Bambu Studio): printer settings + bed size. */
interface BambuTemplate { source: string; printer_model: string; printer_settings_id: string; print_settings_id: string;
  nozzles: number; bed: [number, number]; application: string; saved_at: string; }

/** Print bed presets; the X2D bed size is not known here, set it with "Custom" if it differs. */
const BEDS = [
  { id: 'b256', label: 'Bambu Lab 256 × 256 mm (X1, P1, A1)', w: 256, d: 256 },
  { id: 'h2d', label: 'Bambu Lab H2D 350 × 320 mm', w: 350, d: 320 },
  { id: 'mini', label: 'Bambu Lab A1 mini 180 × 180 mm', w: 180, d: 180 },
  { id: 'custom', label: 'Custom size', w: 0, d: 0 },
];
const POLL_MS = 700;
const REQUEST_TIMEOUT_MS = 20_000;

/** Export tab: the whole set or the selected items, as individual STL files or one 3MF plate file. */
@Component({
  selector: 'app-export-panel',
  imports: [FormsModule],
  templateUrl: './export-panel.html',
  styleUrl: './export-panel.css',
})
export class ExportPanel {
  readonly items = input.required<SetItem[]>();
  readonly selected = input.required<SetItem[]>();
  readonly setName = input('set');
  readonly defaults = input<Record<string, number | boolean>>({});

  private activity = inject(ActivityService);
  private log = inject(ClientLogService);

  readonly beds = BEDS;
  scope: 'set' | 'selection' = 'set';
  format: 'stl' | '3mf' = '3mf';
  baseName = '';
  bedId = 'b256';
  plate = { bed_width: 256, bed_depth: 256, spacing: 6, edge_margin: 5, allow_rotation: true,
            order: 'largest' as 'largest' | 'set', center: true, multiple_plates: true, instances: true,
            use_template: true };

  readonly template = signal<BambuTemplate | null>(null);
  readonly templateMsg = signal('');

  constructor() {
    this.json<{ template: BambuTemplate | null }>(`${API}/api/bambu-template`)
      .then((r) => this.applyTemplate(r.template))
      .catch(() => {});
  }

  /** The template's bed is used for the layout (the printer settings belong to that bed). */
  private applyTemplate(t: BambuTemplate | null) {
    this.template.set(t);
    if (t) { this.plate.bed_width = t.bed[0]; this.plate.bed_depth = t.bed[1]; this.bedId = 'custom'; }
  }

  templateActive() {
    return !!this.template() && this.plate.use_template;
  }

  async setTemplate(ev: Event) {
    const input = ev.target as HTMLInputElement;
    const file = input.files?.[0];
    input.value = '';
    if (!file) return;
    this.templateMsg.set(`Reading ${file.name}…`);
    try {
      const r = await this.json<{ template: BambuTemplate }>(
        `${API}/api/bambu-template?filename=${encodeURIComponent(file.name)}`,
        { method: 'PUT', headers: { 'Content-Type': 'application/octet-stream' }, body: file });
      this.applyTemplate(r.template);
      this.plate.use_template = true;
      this.templateMsg.set(`Template set from ${file.name}.`);
    } catch (e: any) {
      this.templateMsg.set(`${e?.message ?? e}`);
    }
  }

  async removeTemplate() {
    await this.fetchOk(`${API}/api/bambu-template`, { method: 'DELETE' });
    this.template.set(null);
    this.templateMsg.set('Template removed.');
  }

  readonly busy = signal(false);
  readonly status = signal<ExportStatus | null>(null);
  readonly message = signal('');
  readonly error = signal('');

  readonly setPieces = computed(() => this.items().reduce((n, i) => n + i.quantity, 0));
  readonly selPieces = computed(() => this.selected().reduce((n, i) => n + i.quantity, 0));
  readonly canPickFolder = typeof (window as any).showDirectoryPicker === 'function';
  readonly canPickFile = typeof (window as any).showSaveFilePicker === 'function';

  /** Items to export, in set list order. */
  exportItems(): SetItem[] {
    if (this.scope === 'set') return this.items();
    const ids = new Set(this.selected().map((i) => i.id));
    return this.items().filter((i) => ids.has(i.id));
  }

  onBed(id: string) {
    this.bedId = id;
    const b = BEDS.find((x) => x.id === id);
    if (b && b.w) { this.plate.bed_width = b.w; this.plate.bed_depth = b.d; }
  }

  name() {
    return (this.baseName || this.setName() || 'set').trim();
  }

  /** Example file names for the STL option (shown in the UI). */
  exampleNames(): string {
    const it = this.exportItems()[0];
    if (!it) return '';
    const n = it.quantity;
    return `${it.name}_1.stl` + (n > 1 ? ` … ${it.name}_${n}.stl` : '');
  }

  async run() {
    const items = this.exportItems();
    if (!items.length || this.busy()) return;
    this.error.set('');
    this.message.set('');
    this.status.set(null);
    // pickers need the click: choose the target first, write when the job is done
    let dir: any = null;
    let file: any = null;
    try {
      if (this.format === 'stl' && this.canPickFolder) dir = await (window as any).showDirectoryPicker({ mode: 'readwrite' });
      if (this.format === '3mf' && this.canPickFile) {
        file = await (window as any).showSaveFilePicker({
          suggestedName: `${this.name()}.3mf`,
          types: [{ description: '3MF plate file', accept: { 'model/3mf': ['.3mf'] } }],
        });
      }
    } catch (e: any) {
      if (e?.name === 'AbortError') return; // user cancelled the picker
      throw e;
    }

    const body = {
      format: this.format, name: this.name(),
      items: items.map((i) => ({ name: i.name, kind: i.kind, quantity: i.quantity, partId: i.partId ?? null,
                                 params: i.kind === 'parametric' ? { ...this.defaults(), ...i.params } : null })),
      plate: this.plate,
    };
    this.busy.set(true);
    const finish = this.activity.task(`export '${this.name()}' (${this.format.toUpperCase()})`);
    let ok = false;
    try {
      let s = await this.json<ExportStatus>(`${API}/api/export`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      this.status.set(s);
      while (s.state === 'running') {
        await new Promise((r) => setTimeout(r, POLL_MS));
        s = await this.json<ExportStatus>(`${API}/api/export/${s.id}`);
        this.status.set(s);
      }
      if (s.state === 'error') throw new Error(s.errors.at(-1) ?? 'export failed');
      if (s.format === 'stl') await this.saveStl(s, dir);
      else await this.save3mf(s, file);
      ok = true;
    } catch (e: any) {
      this.error.set(`Export failed: ${e?.message ?? e}`);
      this.log.error(`Export failed: ${e?.message ?? e}`);
    } finally {
      finish(ok);
      this.busy.set(false);
    }
  }

  private async saveStl(s: ExportStatus, dir: any) {
    if (!dir) { // no folder picker in this browser: download the ZIP
      this.download(`${API}/api/export/${s.id}/download`, s.result_name);
      this.message.set(`Downloaded ${s.result_name} with ${s.files.length} STL file(s).`);
      return;
    }
    for (let i = 0; i < s.files.length; i++) {
      this.message.set(`Writing ${i + 1}/${s.files.length}: ${s.files[i]}`);
      const data = await this.bytes(`${API}/api/export/${s.id}/files/${i}`);
      const fh = await dir.getFileHandle(s.files[i], { create: true });
      const w = await fh.createWritable();
      await w.write(data);
      await w.close();
    }
    this.message.set(`Wrote ${s.files.length} STL file(s) to the folder "${dir.name}".`);
  }

  private async save3mf(s: ExportStatus, file: any) {
    const url = `${API}/api/export/${s.id}/download`;
    if (!file) {
      this.download(url, s.result_name);
      this.message.set(`Downloaded ${s.result_name} (${s.plates} plate(s)).`);
      return;
    }
    const w = await file.createWritable();
    await w.write(await this.bytes(url));
    await w.close();
    this.message.set(`Saved ${file.name} (${s.plates} plate(s), ${Math.round(s.result_size / 1024)} KB).`);
  }

  private download(url: string, name: string) {
    const a = document.createElement('a');
    a.href = url;
    a.download = name;
    a.click();
  }

  private async fetchOk(url: string, init: RequestInit = {}): Promise<Response> {
    const ctl = new AbortController();
    const t = setTimeout(() => ctl.abort(), REQUEST_TIMEOUT_MS);
    try {
      const r = await fetch(url, { ...init, signal: ctl.signal });
      if (!r.ok) {
        let detail = `${r.status}`;
        try { detail = (await r.json()).detail ?? detail; } catch { /* not JSON */ }
        throw new Error(detail);
      }
      return r;
    } catch (e: any) {
      if (e?.name === 'AbortError') throw new Error(`no response within ${REQUEST_TIMEOUT_MS / 1000} s`);
      throw e;
    } finally {
      clearTimeout(t);
    }
  }

  private async json<T>(url: string, init: RequestInit = {}): Promise<T> {
    return (await this.fetchOk(url, init)).json();
  }

  private async bytes(url: string): Promise<ArrayBuffer> {
    return (await this.fetchOk(url)).arrayBuffer();
  }

  // ---- plate preview ----
  plateList(s: ExportStatus) {
    return Array.from({ length: s.plates }, (_, i) => i);
  }

  piecesOn(s: ExportStatus, plate: number) {
    return s.layout.filter((p) => p.plate === plate);
  }
}
