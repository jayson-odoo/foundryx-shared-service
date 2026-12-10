'use client';

/**
 * The public planner's 3D room (PLANNER-3D-PUBLIC-S1). Plain three.js, our own
 * code: floor, walls cut around the door and window, products as their approved
 * GLB models scaled to the real catalogue box. Drag a product on the floor (it
 * snaps to walls and stops at the last valid spot, rules in `lib/planner3d/room`),
 * drag the empty floor to look around, pinch or wheel to zoom. Walls between the
 * camera and the room fade; detail drops when the frame rate stays low.
 *
 * World units are metres and use the plan's axes: x = room width, z = room
 * length, y up, origin at the room's north-west floor corner.
 */
import { useEffect, useRef } from 'react';
import * as THREE from 'three';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js';
import { RoomEnvironment } from 'three/examples/jsm/environments/RoomEnvironment.js';
import {
  DOOR_HEIGHT_MM,
  WINDOW_SILL_MM,
  WINDOW_TOP_MM,
  moveItem,
  wallLength,
  type Design,
  type Opening,
  type PlacedItem,
  type Wall,
} from '@/lib/planner3d/room';
import {
  fitScale,
  nextQuality,
  startQuality,
  wallSegments,
  wallsToFade,
  type Quality,
} from '@/lib/planner3d/scene-math';
import {
  CAPTURE_VIEWS,
  colourByItem,
  fitCaptureSize,
  flipRows,
  heroView,
  hexToRgb,
  maskLines,
  readMask,
  topView,
  type CaptureCamera,
  type SceneCapture,
} from '@/lib/planner3d/capture';
import type { PlannerCaptureView, PlannerProduct, PlannerViewCapture } from '@/types/planner3d-public';

export interface PlannerSceneProps {
  design: Design;
  products: Map<string, PlannerProduct>;
  selectedId: string | null;
  onSelect: (id: string | null) => void;
  /** Called once when a drag ends with the moved design. */
  onChange: (design: Design) => void;
  /** Hands over the Save capture function once the renderer exists (null when it goes). */
  onCaptureReady?: (capture: SceneCapture | null) => void;
}

const WALL_THICKNESS = 0.08;
const FADED_OPACITY = 0.12;
const BASE_FOV = 45;
const MAX_FOV = 80;

/** The vertical field of view that shows `horizontalDeg` across at this aspect. */
function verticalFov(horizontalDeg: number, aspect: number): number {
  const h = (horizontalDeg * Math.PI) / 180;
  return (2 * Math.atan(Math.tan(h / 2) / aspect) * 180) / Math.PI;
}
const SELECTED_COLOR = 0xff5a00;
const OUTLINE_COLOR = 0x8a8f98;

interface SceneState {
  renderer: THREE.WebGLRenderer;
  scene: THREE.Scene;
  camera: THREE.PerspectiveCamera;
  controls: OrbitControls;
  roomGroup: THREE.Group;
  itemsGroup: THREE.Group;
  walls: Map<Wall, THREE.MeshStandardMaterial>;
  /** Door and window panes: they fade with their wall. */
  panes: { wall: Wall; material: THREE.MeshStandardMaterial; base: number }[];
  itemNodes: Map<string, { group: THREE.Group; outline: THREE.LineSegments; key: string }>;
  quality: Quality;
  roomKey: string;
}

const modelCache = new Map<string, Promise<THREE.Group>>();

function loadModel(url: string): Promise<THREE.Group> {
  let pending = modelCache.get(url);
  if (!pending) {
    pending = new GLTFLoader().loadAsync(url).then((gltf) => gltf.scene);
    pending.catch(() => modelCache.delete(url));
    modelCache.set(url, pending);
  }
  return pending;
}

/**
 * Free what this scene owns. Meshes cloned from a cached model share their
 * geometry, materials and textures with the cache and every other copy, so
 * they are marked `shared` and left alone (the cache keeps them for reuse).
 */
function disposeObject(root: THREE.Object3D): void {
  root.traverse((node) => {
    if (node.userData.shared) return;
    const mesh = node as THREE.Mesh;
    if (mesh.geometry) mesh.geometry.dispose();
    const material = mesh.material as THREE.Material | THREE.Material[] | undefined;
    if (Array.isArray(material)) material.forEach((m) => m.dispose());
    else material?.dispose();
  });
}

function openingHoles(room: Design['room'], openings: Opening[], wall: Wall) {
  return openings
    .filter((o) => o.wall === wall)
    .map((o) => ({
      from: o.centreMm - o.widthMm / 2,
      to: o.centreMm + o.widthMm / 2,
      bottom: o.kind === 'door' ? 0 : WINDOW_SILL_MM,
      top: o.kind === 'door' ? DOOR_HEIGHT_MM : WINDOW_TOP_MM,
    }))
    .filter((h) => h.from >= 0 && h.to <= wallLength(room, wall));
}

/** Place a wall-local rectangle (along, height in mm) on its wall, outside face flush with the room edge. */
function wallPartMesh(
  wall: Wall,
  room: Design['room'],
  part: { from: number; to: number; bottom: number; top: number },
  material: THREE.Material,
): THREE.Mesh {
  const along = (part.to - part.from) / 1000;
  const height = (part.top - part.bottom) / 1000;
  const centreAlong = (part.from + part.to) / 2000;
  const y = (part.bottom + part.top) / 2000;
  const w = room.widthMm / 1000;
  const l = room.lengthMm / 1000;
  const t = WALL_THICKNESS;
  const horizontal = wall === 'north' || wall === 'south';
  const geometry = horizontal
    ? new THREE.BoxGeometry(along + (part.from === 0 ? t : 0) + (part.to >= room.widthMm ? t : 0), height, t)
    : new THREE.BoxGeometry(t, height, along);
  const mesh = new THREE.Mesh(geometry, material);
  const shiftX = ((part.to >= room.widthMm ? t : 0) - (part.from === 0 ? t : 0)) / 2;
  switch (wall) {
    case 'north':
      mesh.position.set(centreAlong + shiftX, y, -t / 2);
      break;
    case 'south':
      mesh.position.set(centreAlong + shiftX, y, l + t / 2);
      break;
    case 'west':
      mesh.position.set(-t / 2, y, centreAlong);
      break;
    case 'east':
      mesh.position.set(w + t / 2, y, centreAlong);
      break;
  }
  mesh.castShadow = false;
  mesh.receiveShadow = true;
  return mesh;
}

function buildRoom(state: SceneState, design: Design): void {
  const { roomGroup } = state;
  disposeObject(roomGroup);
  roomGroup.clear();
  state.walls.clear();
  state.panes = [];
  const { room } = design;
  const w = room.widthMm / 1000;
  const l = room.lengthMm / 1000;

  const floor = new THREE.Mesh(
    new THREE.PlaneGeometry(w, l),
    new THREE.MeshStandardMaterial({ color: 0xd8d1c7, roughness: 0.75 }),
  );
  floor.rotation.x = -Math.PI / 2;
  floor.position.set(w / 2, 0, l / 2);
  floor.receiveShadow = true;
  floor.name = 'floor';
  roomGroup.add(floor);

  const grid = new THREE.GridHelper(Math.max(w, l), Math.round(Math.max(w, l) / 0.3), 0xc4bbaf, 0xc4bbaf);
  grid.position.set(w / 2, 0.001, l / 2);
  grid.scale.set(w / Math.max(w, l), 1, l / Math.max(w, l));
  roomGroup.add(grid);

  for (const wall of ['north', 'south', 'west', 'east'] as Wall[]) {
    const material = new THREE.MeshStandardMaterial({ color: 0xefebe5, roughness: 0.9, transparent: true });
    state.walls.set(wall, material);
    const parts = wallSegments(wallLength(room, wall), room.heightMm, openingHoles(room, design.openings, wall));
    for (const part of parts) {
      const mesh = wallPartMesh(wall, room, part, material);
      mesh.userData.wall = wall;
      roomGroup.add(mesh);
    }
  }

  for (const opening of design.openings) {
    const holes = openingHoles(room, [opening], opening.wall);
    if (holes.length === 0) continue;
    const hole = holes[0];
    const isDoor = opening.kind === 'door';
    const material = new THREE.MeshStandardMaterial({
      color: isDoor ? 0xb9a58c : 0xbfd8e6,
      roughness: isDoor ? 0.7 : 0.05,
      transparent: true,
      opacity: isDoor ? 1 : 0.35,
    });
    state.panes.push({ wall: opening.wall, material, base: material.opacity });
    const pane = wallPartMesh(opening.wall, room, hole, material);
    pane.userData.wall = opening.wall;
    pane.scale.set(
      opening.wall === 'north' || opening.wall === 'south' ? 1 : 0.25,
      1,
      opening.wall === 'north' || opening.wall === 'south' ? 0.25 : 1,
    );
    roomGroup.add(pane);
  }

  const controls = state.controls;
  controls.target.set(w / 2, 0.6, l / 2);
  const span = Math.max(w, l);
  state.camera.position.set(w / 2 + span * 0.45, span * 0.85 + 1.4, l + span * 0.75);
  controls.minDistance = 1;
  controls.maxDistance = span * 3.5 + 3;
  controls.update();
}

function itemKey(item: PlacedItem): string {
  return `${item.code}|${item.alongMm}|${item.depthMm}|${item.heightMm}`;
}

/** Outline box + the product's model fitted into it. The model loads in the background. */
function buildItem(item: PlacedItem, product: PlannerProduct | undefined): { group: THREE.Group; outline: THREE.LineSegments } {
  const group = new THREE.Group();
  group.name = `item:${item.id}`;
  group.userData.itemId = item.id;
  const along = item.alongMm / 1000;
  const height = item.heightMm / 1000;
  const depth = item.depthMm / 1000;

  const hitBox = new THREE.Mesh(
    new THREE.BoxGeometry(along, height, depth),
    new THREE.MeshBasicMaterial({ visible: false }),
  );
  hitBox.position.y = height / 2;
  hitBox.userData.itemId = item.id;
  group.add(hitBox);

  const outline = new THREE.LineSegments(
    new THREE.EdgesGeometry(new THREE.BoxGeometry(along, height, depth)),
    new THREE.LineBasicMaterial({ color: OUTLINE_COLOR, transparent: true, opacity: 0.6 }),
  );
  outline.position.y = height / 2;
  group.add(outline);

  if (product) {
    loadModel(product.modelUrl)
      .then((source) => {
        const model = source.clone(true);
        const holder = new THREE.Group();
        holder.add(model);
        holder.rotation.y = ((product.facingDeg ?? 0) * Math.PI) / 180;
        holder.updateMatrixWorld(true);
        const bounds = new THREE.Box3().setFromObject(holder);
        const size = bounds.getSize(new THREE.Vector3());
        const scale = fitScale(size, { along, height, depth });
        if (!scale) return;
        const fitted = new THREE.Group();
        fitted.add(holder);
        fitted.scale.set(scale.x, scale.y, scale.z);
        const centre = bounds.getCenter(new THREE.Vector3());
        holder.position.set(-centre.x, -bounds.min.y, -centre.z);
        fitted.traverse((node) => {
          const mesh = node as THREE.Mesh;
          node.userData.shared = true;
          if (mesh.isMesh) {
            mesh.castShadow = true;
            mesh.receiveShadow = true;
            mesh.userData.itemId = item.id;
          }
        });
        group.add(fitted);
        if (!outline.userData.selected) outline.visible = false;
      })
      .catch(() => {
        // The outline box of the real size stays when a model cannot load.
      });
  }
  return { group, outline };
}

function placeGroup(group: THREE.Group, item: PlacedItem): void {
  group.position.set(item.x / 1000, item.mountMm / 1000, item.z / 1000);
  group.rotation.y = (item.rotation * Math.PI) / 180;
}

function syncItems(state: SceneState, design: Design, products: Map<string, PlannerProduct>): void {
  const seen = new Set<string>();
  for (const item of design.items) {
    seen.add(item.id);
    let node = state.itemNodes.get(item.id);
    const key = itemKey(item);
    if (node && node.key !== key) {
      state.itemsGroup.remove(node.group);
      disposeObject(node.group);
      node = undefined;
    }
    if (!node) {
      const built = buildItem(item, products.get(item.code));
      node = { ...built, key };
      state.itemNodes.set(item.id, node);
      state.itemsGroup.add(built.group);
    }
    placeGroup(node.group, item);
  }
  for (const [id, node] of Array.from(state.itemNodes.entries())) {
    if (!seen.has(id)) {
      state.itemsGroup.remove(node.group);
      disposeObject(node.group);
      state.itemNodes.delete(id);
    }
  }
}

function syncSelection(state: SceneState, selectedId: string | null): void {
  for (const [id, node] of Array.from(state.itemNodes.entries())) {
    const selected = id === selectedId;
    const material = node.outline.material as THREE.LineBasicMaterial;
    material.color.setHex(selected ? SELECTED_COLOR : OUTLINE_COLOR);
    material.opacity = selected ? 1 : 0.6;
    node.outline.userData.selected = selected;
    const hasModel = node.group.children.length > 2;
    node.outline.visible = selected || !hasModel;
  }
}

function applyQuality(state: SceneState): void {
  state.renderer.setPixelRatio(state.quality.pixelRatio);
  state.renderer.shadowMap.enabled = state.quality.shadows;
  state.scene.traverse((node) => {
    const light = node as THREE.DirectionalLight;
    if (light.isDirectionalLight) light.castShadow = state.quality.shadows;
  });
}

function canvasBlob(canvas: HTMLCanvasElement): Promise<Blob> {
  return new Promise((resolve, reject) => {
    canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error('capture'))), 'image/png');
  });
}

function sizedCanvas(width: number, height: number): { canvas: HTMLCanvasElement; ctx: CanvasRenderingContext2D } {
  const canvas = document.createElement('canvas');
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext('2d');
  if (!ctx) throw new Error('capture');
  return { canvas, ctx };
}

function placeCamera(camera: THREE.PerspectiveCamera, view: CaptureCamera): void {
  camera.up.set(...view.up);
  camera.position.set(...view.position);
  camera.lookAt(...view.target);
}

/**
 * Draws the three Save views (S5-AC-30): per view the normal picture, a grey depth picture
 * and a flat-colour product mask, all the same size (long side 1536). The scene and depth
 * pictures are drawn on the page's own canvas and copied out in the same task; the mask is
 * drawn into an unsmoothed render target (no anti-aliasing, lighting, tone mapping or colour
 * conversion) and read back, so its colours are exact; lines with no pixel are left out.
 */
function captureScene(
  state: SceneState,
  host: HTMLElement,
  liveCamera: THREE.PerspectiveCamera,
  design: Design,
  resize: () => void,
): Promise<PlannerViewCapture[]> {
  const { renderer, scene, roomGroup, itemsGroup } = state;
  const { width, height } = fitCaptureSize(host.clientWidth, host.clientHeight);
  const aspect = width / height;
  const lines = maskLines(design);
  const itemColour = colourByItem(design);

  const cameras: Record<PlannerCaptureView, THREE.PerspectiveCamera> = {
    hero: new THREE.PerspectiveCamera(BASE_FOV, aspect, 0.05, 100),
    top: new THREE.PerspectiveCamera(BASE_FOV, aspect, 0.05, 100),
    current: liveCamera.clone(),
  };
  placeCamera(cameras.hero, heroView(design.room));
  placeCamera(cameras.top, topView(design.room, BASE_FOV, aspect));
  for (const camera of Object.values(cameras)) {
    camera.aspect = aspect;
    camera.updateProjectionMatrix();
    camera.updateMatrixWorld(true);
  }

  // What every capture changes, put back in `finally`.
  const saved = {
    background: scene.background,
    environment: scene.environment,
    toneMapping: renderer.toneMapping,
    roomVisible: roomGroup.visible,
    visible: new Map<THREE.Object3D, boolean>(),
  };
  const hide = (node: THREE.Object3D) => {
    if (!saved.visible.has(node)) saved.visible.set(node, node.visible);
    node.visible = false;
  };
  const maskMaterials = new Map<string, THREE.MeshBasicMaterial>();
  const swapped: { mesh: THREE.Mesh; material: THREE.Material | THREE.Material[] }[] = [];
  const depthMaterial = new THREE.MeshDepthMaterial();
  const target = new THREE.WebGLRenderTarget(width, height, {
    samples: 0,
    type: THREE.UnsignedByteType,
    format: THREE.RGBAFormat,
    depthBuffer: true,
  });
  target.texture.colorSpace = THREE.NoColorSpace;
  const drawn: { name: PlannerCaptureView; maskColours: Record<string, string>; canvases: HTMLCanvasElement[] }[] = [];

  const copyCanvas = (): HTMLCanvasElement => {
    const { canvas, ctx } = sizedCanvas(width, height);
    ctx.drawImage(renderer.domElement, 0, 0, width, height);
    return canvas;
  };

  try {
    renderer.setPixelRatio(1);
    renderer.setSize(width, height, false);
    // Outlines (selection, boxes of models still loading) are never part of a capture.
    itemsGroup.traverse((node) => {
      if ((node as THREE.LineSegments).isLineSegments) hide(node);
    });
    for (const name of CAPTURE_VIEWS) {
      const camera = cameras[name];
      // Walls between this camera and the room are left out, as they fade on screen.
      const faded = new Set(wallsToFade(design.room, { x: camera.position.x, z: camera.position.z }));
      const fadedNodes: THREE.Object3D[] = [];
      roomGroup.traverse((node) => {
        if (node.userData.wall && faded.has(node.userData.wall as Wall) && node.visible) fadedNodes.push(node);
      });
      fadedNodes.forEach(hide);

      // 1. scene: the normal picture.
      renderer.render(scene, camera);
      const sceneCanvas = copyCanvas();

      // 2. depth: grey, near = light.
      scene.overrideMaterial = depthMaterial;
      scene.background = new THREE.Color(0x000000);
      renderer.toneMapping = THREE.NoToneMapping;
      renderer.render(scene, camera);
      const depthCanvas = copyCanvas();
      scene.overrideMaterial = null;

      // 3. mask: products only, one flat colour per line, black everywhere else.
      const roomWasVisible = roomGroup.visible;
      roomGroup.visible = false;
      scene.environment = null;
      itemsGroup.traverse((node) => {
        const mesh = node as THREE.Mesh;
        if (!mesh.isMesh || !node.visible) return;
        const material = mesh.material as THREE.Material | THREE.Material[];
        const first = Array.isArray(material) ? material[0] : material;
        if (!first || first.visible === false) return; // the invisible hit box
        const colour = itemColour.get(mesh.userData.itemId as string);
        if (!colour) return;
        let flat = maskMaterials.get(colour);
        if (!flat) {
          const [r, g, b] = hexToRgb(colour);
          // Set in the working (linear) space with no output conversion: the stored bytes are r, g, b.
          flat = new THREE.MeshBasicMaterial({
            color: new THREE.Color().setRGB(r / 255, g / 255, b / 255, THREE.LinearSRGBColorSpace),
            toneMapped: false,
            fog: false,
          });
          maskMaterials.set(colour, flat);
        }
        swapped.push({ mesh, material });
        mesh.material = flat;
      });
      renderer.setRenderTarget(target);
      renderer.setClearColor(0x000000, 1);
      renderer.clear(true, true, true);
      renderer.render(scene, camera);
      const raw = new Uint8Array(width * height * 4);
      renderer.readRenderTargetPixels(target, 0, 0, width, height, raw);
      renderer.setRenderTarget(null);
      for (const { mesh, material } of swapped.splice(0)) mesh.material = material;
      roomGroup.visible = roomWasVisible;
      scene.environment = saved.environment;
      scene.background = saved.background;
      renderer.toneMapping = saved.toneMapping;

      const pixels = flipRows(raw, width, height);
      const maskColours = readMask(pixels, lines);
      const { canvas: maskCanvas, ctx } = sizedCanvas(width, height);
      ctx.putImageData(new ImageData(pixels, width, height), 0, 0);

      for (const node of fadedNodes) {
        node.visible = saved.visible.get(node) ?? true;
        saved.visible.delete(node);
      }
      drawn.push({ name, maskColours, canvases: [sceneCanvas, depthCanvas, maskCanvas] });
    }
  } finally {
    for (const { mesh, material } of swapped) mesh.material = material;
    scene.overrideMaterial = null;
    scene.background = saved.background;
    scene.environment = saved.environment;
    renderer.toneMapping = saved.toneMapping;
    renderer.setRenderTarget(null);
    roomGroup.visible = saved.roomVisible;
    for (const [node, visible] of Array.from(saved.visible.entries())) node.visible = visible;
    target.dispose();
    depthMaterial.dispose();
    maskMaterials.forEach((m) => m.dispose());
    applyQuality(state);
    resize();
  }

  return Promise.all(
    drawn.map(async ({ name, maskColours, canvases }) => {
      const [sceneBlob, depthBlob, maskBlob] = await Promise.all(canvases.map(canvasBlob));
      return { name, maskColours, scene: sceneBlob, depth: depthBlob, mask: maskBlob };
    }),
  );
}

export default function PlannerScene({
  design,
  products,
  selectedId,
  onSelect,
  onChange,
  onCaptureReady,
}: PlannerSceneProps) {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const stateRef = useRef<SceneState | null>(null);
  const designRef = useRef(design);
  const callbacks = useRef({ onSelect, onChange, onCaptureReady });
  callbacks.current = { onSelect, onChange, onCaptureReady };

  // Mount once: renderer, camera, lights, controls, input and the render loop.
  useEffect(() => {
    const host = hostRef.current;
    if (!host) return undefined;
    const renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: 'high-performance' });
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 0.85;
    renderer.outputColorSpace = THREE.SRGBColorSpace;
    renderer.shadowMap.type = THREE.PCFShadowMap;
    renderer.domElement.className = 'block h-full w-full touch-none';
    host.appendChild(renderer.domElement);

    const scene = new THREE.Scene();
    scene.background = new THREE.Color(0xe4e0da);
    const pmrem = new THREE.PMREMGenerator(renderer);
    const environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
    scene.environment = environment;
    scene.add(new THREE.HemisphereLight(0xffffff, 0xd9d4cc, 0.35));
    const sun = new THREE.DirectionalLight(0xffffff, 1.4);
    sun.position.set(4, 7, 3);
    sun.shadow.mapSize.set(1024, 1024);
    sun.shadow.camera.left = -6;
    sun.shadow.camera.right = 6;
    sun.shadow.camera.top = 6;
    sun.shadow.camera.bottom = -6;
    sun.shadow.radius = 4;
    scene.add(sun);
    scene.add(sun.target);

    const camera = new THREE.PerspectiveCamera(BASE_FOV, 1, 0.05, 100);
    const roomGroup = new THREE.Group();
    const itemsGroup = new THREE.Group();
    scene.add(roomGroup, itemsGroup);

    // Item drag listener first, so it decides before the orbit controls do.
    const raycaster = new THREE.Raycaster();
    const pointer = new THREE.Vector2();
    const floorPlane = new THREE.Plane(new THREE.Vector3(0, 1, 0), 0);
    let drag: { id: string; offsetX: number; offsetZ: number; working: Design; moved: boolean } | null = null;
    let downAt: { x: number; y: number } | null = null;
    const pointers = new Set<number>();

    const toPointer = (event: PointerEvent) => {
      const rect = renderer.domElement.getBoundingClientRect();
      pointer.set(((event.clientX - rect.left) / rect.width) * 2 - 1, -((event.clientY - rect.top) / rect.height) * 2 + 1);
      raycaster.setFromCamera(pointer, camera);
    };
    const floorPoint = (): THREE.Vector3 | null => raycaster.ray.intersectPlane(floorPlane, new THREE.Vector3());

    const onPointerDown = (event: PointerEvent) => {
      pointers.add(event.pointerId);
      downAt = { x: event.clientX, y: event.clientY };
      if (pointers.size > 1) {
        drag = null;
        controls.enabled = true;
        return;
      }
      toPointer(event);
      const hit = raycaster.intersectObjects(itemsGroup.children, true).find((h) => h.object.userData.itemId);
      if (!hit) return;
      const id = hit.object.userData.itemId as string;
      const item = designRef.current.items.find((i) => i.id === id);
      const point = floorPoint();
      if (!item || !point) return;
      callbacks.current.onSelect(id);
      controls.enabled = false;
      drag = { id, offsetX: item.x - point.x * 1000, offsetZ: item.z - point.z * 1000, working: designRef.current, moved: false };
      renderer.domElement.setPointerCapture(event.pointerId);
    };

    const onPointerMove = (event: PointerEvent) => {
      if (!drag) return;
      toPointer(event);
      const point = floorPoint();
      if (!point) return;
      const next = moveItem(drag.working, drag.id, { x: point.x * 1000 + drag.offsetX, z: point.z * 1000 + drag.offsetZ });
      if (next === drag.working) return;
      drag.working = next;
      drag.moved = true;
      const item = next.items.find((i) => i.id === drag?.id);
      const node = drag && stateRef.current?.itemNodes.get(drag.id);
      if (item && node) placeGroup(node.group, item);
    };

    const onPointerUp = (event: PointerEvent) => {
      pointers.delete(event.pointerId);
      const tap = downAt && Math.hypot(event.clientX - downAt.x, event.clientY - downAt.y) < 6;
      if (drag) {
        if (drag.moved) callbacks.current.onChange(drag.working);
        drag = null;
        controls.enabled = true;
        return;
      }
      if (tap && pointers.size === 0) {
        toPointer(event);
        const hit = raycaster.intersectObjects(itemsGroup.children, true).find((h) => h.object.userData.itemId);
        callbacks.current.onSelect(hit ? (hit.object.userData.itemId as string) : null);
      }
    };

    renderer.domElement.addEventListener('pointerdown', onPointerDown, { capture: true });
    renderer.domElement.addEventListener('pointermove', onPointerMove);
    renderer.domElement.addEventListener('pointerup', onPointerUp);
    renderer.domElement.addEventListener('pointercancel', onPointerUp);

    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.dampingFactor = 0.08;
    controls.enablePan = false;
    controls.maxPolarAngle = Math.PI / 2 - 0.08;
    controls.minPolarAngle = 0.15;
    controls.touches = { ONE: THREE.TOUCH.ROTATE, TWO: THREE.TOUCH.DOLLY_ROTATE };

    const state: SceneState = {
      renderer,
      scene,
      camera,
      controls,
      roomGroup,
      itemsGroup,
      walls: new Map(),
      panes: [],
      itemNodes: new Map(),
      quality: startQuality(window.devicePixelRatio || 1),
      roomKey: '',
    };
    stateRef.current = state;
    applyQuality(state);

    const resize = () => {
      const width = host.clientWidth || 1;
      const height = host.clientHeight || 1;
      renderer.setSize(width, height, false);
      camera.aspect = width / height;
      // On a tall phone screen keep about the same SIDEWAYS view as on a laptop,
      // so the room is not cut to a sliver (capped so the picture does not bend).
      camera.fov = camera.aspect >= 1 ? BASE_FOV : Math.min(MAX_FOV, verticalFov(BASE_FOV * 0.9, camera.aspect));
      camera.updateProjectionMatrix();
    };
    resize();
    const observer = new ResizeObserver(resize);
    observer.observe(host);

    let frame = 0;
    let frames = 0;
    let windowStart = performance.now();
    const loop = () => {
      frame = requestAnimationFrame(loop);
      if (document.hidden) return;
      controls.update();
      const room = designRef.current.room;
      const faded = new Set(wallsToFade(room, { x: camera.position.x, z: camera.position.z }));
      for (const [wall, material] of Array.from(state.walls.entries())) {
        const opacity = faded.has(wall) ? FADED_OPACITY : 1;
        material.opacity = opacity;
        material.depthWrite = opacity === 1;
      }
      for (const pane of state.panes) {
        const fadedPane = faded.has(pane.wall);
        pane.material.opacity = fadedPane ? pane.base * FADED_OPACITY : pane.base;
        pane.material.depthWrite = !fadedPane && pane.base === 1;
      }
      renderer.render(scene, camera);
      frames += 1;
      const now = performance.now();
      if (now - windowStart >= 2000) {
        const fps = (frames * 1000) / (now - windowStart);
        const next = nextQuality(state.quality, fps);
        if (next !== state.quality) {
          state.quality = next;
          applyQuality(state);
          resize();
        }
        frames = 0;
        windowStart = now;
      }
    };
    loop();

    callbacks.current.onCaptureReady?.((captured: Design) => {
      if (stateRef.current !== state) return Promise.reject(new Error('capture'));
      return captureScene(state, host, camera, captured, resize);
    });

    return () => {
      callbacks.current.onCaptureReady?.(null);
      cancelAnimationFrame(frame);
      observer.disconnect();
      renderer.domElement.removeEventListener('pointerdown', onPointerDown, { capture: true });
      renderer.domElement.removeEventListener('pointermove', onPointerMove);
      renderer.domElement.removeEventListener('pointerup', onPointerUp);
      renderer.domElement.removeEventListener('pointercancel', onPointerUp);
      controls.dispose();
      disposeObject(scene);
      environment.dispose();
      pmrem.dispose();
      renderer.dispose();
      // Hand the GL context back now: going back and forth between steps must not pile them up.
      renderer.forceContextLoss();
      renderer.domElement.remove();
      stateRef.current = null;
    };
  }, []);

  // Keep the scene in step with the design.
  useEffect(() => {
    designRef.current = design;
    const state = stateRef.current;
    if (!state) return;
    const roomKey = JSON.stringify([design.room, design.openings]);
    if (roomKey !== state.roomKey) {
      state.roomKey = roomKey;
      buildRoom(state, design);
    }
    syncItems(state, design, products);
    syncSelection(state, selectedId);
  }, [design, products, selectedId]);

  return <div ref={hostRef} className="relative h-full w-full overflow-hidden" data-testid="planner-scene" />;
}

