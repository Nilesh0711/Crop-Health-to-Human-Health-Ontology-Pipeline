import assert from 'node:assert/strict'
import test from 'node:test'
import { readFile, readdir } from 'node:fs/promises'
import { createServer } from 'vite'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'

test('active entry point loads only the ontology browser and its minimal stylesheet', async () => {
  const entry = await readFile(new URL('../src/main.jsx', import.meta.url), 'utf8')
  assert.match(entry, /ontology\/OntologyApp/)
  assert.doesNotMatch(entry, /Graph|pathways\.css|base\.css/)
  for (const name of await readdir(new URL('../src/ontology/', import.meta.url))) {
    const source = await readFile(new URL(`../src/ontology/${name}`, import.meta.url), 'utf8')
    assert.doesNotMatch(source, /from ['"].*(?:GraphView|ResearchNetwork|cytoscape)|request\(['"]\/(?:graph|pathways|pathway-assessments)/)
  }
})

test('ontology browser offers hierarchy categories without a graph or dashboard metrics', async () => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, entries: [] }, appType: 'custom' })
  try {
    const { default: App } = await server.ssrLoadModule('/src/ontology/OntologyApp.jsx')
    const html = renderToStaticMarkup(React.createElement(App))
    assert.match(html, /Classes/)
    assert.match(html, /Object properties \(12\)/)
    assert.doesNotMatch(html, /Data properties/)
    assert.match(html, /Name, synonym or identifier/)
    assert.match(html, /Entity registry/)
    assert.doesNotMatch(html, /Relation registry/)
    assert.match(html, /All claims/)
    assert.doesNotMatch(html, />Reasoning</)
    assert.doesNotMatch(html, />Appendix</)
    assert.doesNotMatch(html, />Tester</)
    assert.match(html, /Indian soil &amp; crops, food processing, and human health/)
    assert.doesNotMatch(html, /potato composition/i)
    assert.match(html, /Reference Ontologies/)
    assert.match(html, /Reference ontologies \(16\)/)
    assert.match(html, /Indian Soil &amp; Crop Agronomy/)
    assert.match(html, /Food Composition &amp; Processing/)
    assert.match(html, /Indian Diet &amp; Human Health/)
    assert.match(html, /Chemistry &amp; Core Relations/)
    assert.doesNotMatch(html, /Linked assertions and source evidence|Browse reference properties|Show extraction properties/)
    assert.doesNotMatch(html, /Ontology browser|Source fidelity and external validation are paused/)
    assert.doesNotMatch(html, /<canvas|cytoscape|network-metrics|overview-card|Show graph/)
    const { Link } = await server.ssrLoadModule('/src/ontology/useData.jsx')
    assert.doesNotMatch(renderToStaticMarkup(React.createElement(Link, { iri: 'javascript:alert(1)' })), /href=/)
  } finally { await server.close() }
})

test('published viewer hides execution and settings but preserves saved results', async () => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, entries: [] }, appType: 'custom' })
  try {
    const { default: Runs } = await server.ssrLoadModule('/src/ontology/Runs.jsx')
    const html = renderToStaticMarkup(React.createElement(Runs, {
      pdfs: [{ id: 'paper', title: 'Published paper', status: 'completed' }],
      health: { capabilities: { execute: false, read_only: true } }, onRefresh() {},
    }))
    assert.doesNotMatch(html, /Run pipeline|New extraction and grounding|Ground saved claims|Extraction and model settings|type="file"|\.run-claims/)
    assert.match(html, /Published paper/)
  } finally { await server.close() }
})

test('EntityCardDetails and progressive-disclosure MappingReview/Entities render cleanly without SKOS or Aliases preview', async () => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true, entries: [] }, appType: 'custom' })
  try {
    const { default: EntityCardDetails } = await server.ssrLoadModule('/src/ontology/EntityCardDetails.jsx')
    const { default: Entities } = await server.ssrLoadModule('/src/ontology/Entities.jsx')
    const { default: MappingReview } = await server.ssrLoadModule('/src/ontology/MappingReview.jsx')

    const cardHtml = renderToStaticMarkup(React.createElement(EntityCardDetails, {
      title: 'subject details',
      prefLabel: 'potato',
      altLabels: ['aloo', 'batata', 'Solanum tuberosum'],
      hiddenLabels: ['White potatoes', 'aaloo'],
      entityCard: {
        canonical_name: 'potato',
        entity_kind: 'food',
        category: [['root vegetable'], []],
        alt_names: [['aloo'], ['batata']],
        scientific_name: [['Solanum tuberosum'], []],
        varieties: [[], []],
        description: [[], []],
      },
    }))
    assert.match(cardHtml, /Preferred label/)
    assert.match(cardHtml, /Synonyms/)
    assert.match(cardHtml, /Paper mentions/)
    assert.match(cardHtml, /Entity profile/)
    assert.doesNotMatch(cardHtml, /SKOS|Stage 2|prefLabel|altLabels|hiddenLabels/)
    assert.match(cardHtml, /Background knowledge/)
    assert.match(cardHtml, /From papers/)
    assert.match(cardHtml, /Solanum tuberosum/)

    const entitiesHtml = renderToStaticMarkup(React.createElement(Entities, { revision: 0, onTerm() {} }))
    assert.match(entitiesHtml, /Search name, alias, mention or identifier/)
    assert.doesNotMatch(entitiesHtml, /SKOS|Stage 2|Aliases:/)

    const reviewHtml = renderToStaticMarkup(React.createElement(MappingReview, {
      revision: 0, onRefresh() {}, pdfs: [], onTerm() {}, canReview: false,
    }))
    assert.match(reviewHtml, /All claims/)
    assert.match(reviewHtml, /aria-label="Claim view"/)
  } finally { await server.close() }
})
