/* Shared Entity Starter Brief Templates — SpatialOps, LLC Flightdeck */
(function (global) {
  'use strict';

  var ENTITY_STARTER_TEMPLATES = {
    'SpatialOps': [
      {
        id: 'spatialops-telemetry-rig',
        label: 'Telemetry Enclosure & HUD',
        isolated: true,
        brief: 'CNC 6061 aluminum enclosure & PoE carrier for ESP32-P4 MIPI-DSI telemetry HUD. Deliver parametric OpenSCAD/STEP files, BOM with +/-0.15mm tolerances, Typst 0.15.1 client dossier, and Stage 03-M1 quote.'
      },
      {
        id: 'spatialops-automation-pipeline',
        label: 'n8n & RAG Automation Pipeline',
        isolated: true,
        brief: 'Deterministic multi-stage webhook and Qdrant 768-D RAG pipeline deployment on server726 with idempotency lock, isolation guardrails, and Typst engineering handoff dossier.'
      },
      {
        id: 'spatialops-internal-rd',
        label: 'Internal R&D Prototype',
        isolated: false,
        brief: 'Internal SpatialOps R&D jig and sensor validation fixture. Include CAD revision tracking, test plan, and 768-D knowledge indexing.'
      }
    ],
    'SLCreations': [
      {
        id: 'slc-laser-engrave',
        label: 'Custom Laser / CNC Fabrication',
        isolated: true,
        brief: 'Custom studio fabrication run: walnut & anodized aluminum display piece with precision laser engraving and satin finish. Provide cut-file vectors, material BOM, and studio production quote.'
      },
      {
        id: 'slc-bas-relief',
        label: 'Bas-Relief Frame & Mounting',
        isolated: true,
        brief: 'Bespoke CNC bas-relief frame with concealed wall cleat hardware and protective matte clearcoat. Include CAD dimensions, tooling hours, and packaging spec.'
      }
    ],
    'Defiant Fungi': [
      {
        id: 'df-fruiting-sensor',
        label: 'Fruiting Chamber Sensor Kit',
        isolated: true,
        brief: 'Automated humidity, CO2, and fresh-air exchange monitoring package for gourmet mushroom fruiting chamber. Include substrate/spawn batch log, environmental targets, and SOP sheet.'
      },
      {
        id: 'df-cultivation-batch',
        label: 'Small-Batch Cultivation Run',
        isolated: false,
        brief: 'Small-batch gourmet lion\'s mane and oyster cultivation run: sterilized hardwood substrate blocks, inoculation log, autoclave schedule, and retail packaging COGS.'
      }
    ],
    'FieldIT': [
      {
        id: 'fieldit-network-dispatch',
        label: 'On-Site Network & PoE Dispatch',
        isolated: true,
        brief: 'On-site FieldIT dispatch for managed PoE switch installation, Cat6A rack termination, AP placement verification, and client network handoff documentation.'
      },
      {
        id: 'fieldit-workstation-refresh',
        label: 'Workstation & Endpoint Refresh',
        isolated: true,
        brief: 'Client office endpoint refresh: hardware staging, encrypted data migration, BitLocker/MDM enrollment, and post-cutover verification checklist.'
      }
    ],
    'FieldIT-WhiteLabel': [
      {
        id: 'fieldit-wl-msp-dispatch',
        label: 'White-Label MSP Smart Hands',
        isolated: true,
        brief: 'White-label MSP on-site smart-hands dispatch (zero SpatialOps/FieldIT branding marks). Rack-and-stack firewall/switch replacement, patch verification, and neutral partner sign-off packet.'
      },
      {
        id: 'fieldit-wl-site-survey',
        label: 'White-Label Wi-Fi / Cabling Survey',
        isolated: true,
        brief: 'Neutral white-label wireless heatmap and MDF/IDF cabling audit for partner MSP client. Strict [CLIENT-ISOLATED] containment with unbranded PDF deliverable.'
      }
    ]
  };

  global.FLIGHTDECK_STARTER_TEMPLATES = ENTITY_STARTER_TEMPLATES;
})(typeof window !== 'undefined' ? window : globalThis);
