---
tier: shared
name: seo-audit
description: "Audit SEO + GEO technique d'un site Next.js : Lighthouse, sitemap, metadata, structured data, Core Web Vitals, visibilite dans les reponses IA (GEO). Use: SEO, GEO, audit SEO, visibilite IA, AI search, performance web, sitemap, metadata, lighthouse, core web vitals."
allowed-tools: Bash, Read, Glob, Grep, Write, Edit
---

## Pré-requis environnement (.claude/rules/06-dette-zero.md)

```bash
command -v node >/dev/null 2>&1 || echo "[skip-anomalie] node absent : installer Node.js 20+"
command -v npx >/dev/null 2>&1 || echo "[skip-anomalie] npx absent : installer Node.js 20+ (npx fourni avec npm)"
```

# Skill /seo-audit : Audit SEO technique

## Objectif

Auditer un projet Next.js pour identifier les problemes SEO techniques et proposer des corrections. Couvre : metadata, sitemap, robots.txt, Core Web Vitals, structured data, images, liens, et la couche **GEO** (Generative Engine Optimization : etre cite par ChatGPT/Claude/Perplexity/AI Overviews quand un prospect pose une question).

## Procedure

### Etape 1 : Identifier le projet

Determiner le repo Next.js cible. Si non precise, demander.
Projets Next.js WinCorp : `wincorp-bifrost` ; pour un site Frigg, passer le chemin du site lui-meme (`wincorp-frigg/sites/<site>`), la racine du monorepo n'est pas un projet Next.js.

```bash
WORKSPACE="$(cygpath "$USERPROFILE")/Documents/wincorp-workspace"
PROJECT="${1:-wincorp-bifrost}"
PROJECT_DIR="$WORKSPACE/$PROJECT"

echo "=== Audit SEO : $PROJECT ==="
[ -f "$PROJECT_DIR/next.config.js" ] || [ -f "$PROJECT_DIR/next.config.mjs" ] || [ -f "$PROJECT_DIR/next.config.ts" ] || echo "[skip-anomalie] pas un projet Next.js : verifier le chemin (site Frigg = wincorp-frigg/sites/<site>)"
[ -d "$PROJECT_DIR/src" ] || echo "[skip-anomalie] $PROJECT_DIR/src absent : les recherches des etapes suivantes reviendraient vides sans le dire"
```

### Etape 2 : Verifier next-sitemap

```bash
cd "$PROJECT_DIR"
echo "--- next-sitemap ---"
grep -q "next-sitemap" package.json 2>/dev/null && echo "OK: installe" || echo "MISSING: pnpm add next-sitemap"
ls next-sitemap.config.* 2>/dev/null || echo "MISSING: next-sitemap.config.js"
ls public/sitemap*.xml 2>/dev/null || echo "WARN: pas de sitemap genere"
ls public/robots.txt 2>/dev/null || echo "WARN: pas de robots.txt"
```

Si `next-sitemap` est absent, proposer l'installation :

```javascript
// next-sitemap.config.js
module.exports = {
  siteUrl: process.env.SITE_URL || 'https://domain.com',
  generateRobotsTxt: true,
  sitemapSize: 7000,
}
```

Et ajouter au `package.json` scripts : `"postbuild": "next-sitemap"`

### Etape 3 : Scanner les metadata

Chercher les metadata dans les layouts et pages :

```bash
echo "--- Metadata ---"
grep -rn "export const metadata" "$PROJECT_DIR/src/" 2>/dev/null | head -20
grep -rn "generateMetadata" "$PROJECT_DIR/src/" 2>/dev/null | head -20
```

Verifier pour chaque page/layout :
- [ ] `title` present et < 60 caracteres
- [ ] `description` present et < 160 caracteres
- [ ] `openGraph` (title, description, images)
- [ ] `alternates.canonical` defini

Reporter les pages sans metadata.

### Etape 4 : Verifier les images

```bash
echo "--- Images ---"
# Chercher les <img> natifs (devrait etre next/image)
grep -rn "<img " "$PROJECT_DIR/src/" 2>/dev/null | grep -v "node_modules" | head -10
echo ""
# Chercher les imports next/image
grep -rn "from.*next/image" "$PROJECT_DIR/src/" 2>/dev/null | wc -l
echo " composants utilisent next/image"
```

Signaler :
- Images `<img>` natives (remplacer par `next/image`)
- Images sans `alt`
- Images non-WebP dans `public/`

### Etape 5 : Structured Data (JSON-LD)

```bash
echo "--- Schema.org ---"
grep -rn "application/ld+json" "$PROJECT_DIR/src/" 2>/dev/null | head -10
grep -rn "schema.org" "$PROJECT_DIR/src/" 2>/dev/null | head -10
```

Types retires par Google (ne plus les recommander pour un affichage enrichi) : `FAQPage` (plus aucun affichage depuis le 7 mai 2026, tous sites), `HowTo` (09/2023), `VehicleListing`, `EstimatedSalary`, `SpecialAnnouncement`, Course Info, Learning video (documentation retiree 09/2025). `ClaimReview` : changement annonce en 06/2025, retrait non confirme au 05/12/2026. Un `FAQPage` deja present se signale en simple information, sans demander son retrait. Source : https://developers.google.com/search/updates (verifier la page avant d'affirmer un retrait plus recent).

**Garde d'honnetete des faits (obligatoire).** Une fiche JSON-LD proposee ne contient QUE des faits confirmes par le client ou visibles sur son site : jamais de prix, note d'avis, nombre de clients, annee de creation, horaires ou diplome devines. Un fait manquant est OMIS de la fiche (elle reste valide) et liste dans la section « A confirmer par le client » du rapport (Etape 8).

Si absent, proposer un schema de base :

```typescript
// components/JsonLd.tsx
export function JsonLd({ data }: { data: Record<string, unknown> }) {
  return (
    <script
      type="application/ld+json"
      dangerouslySetInnerHTML={{ __html: JSON.stringify(data) }}
    />
  )
}
```

### Etape 6 : Core Web Vitals (si deploye)

```bash
SITE_URL="${2:-}"
if [ -n "$SITE_URL" ]; then
  echo "--- Lighthouse ---"
  npx lighthouse "$SITE_URL" --output=json --output-path=./lighthouse-report.json --chrome-flags="--headless" 2>&1 | tail -5

  # Extraire les metriques cles
  node -e "
    const r = require('./lighthouse-report.json');
    const a = r.audits;
    console.log('LCP:', a['largest-contentful-paint']?.displayValue);
    console.log('INP:', a['interaction-to-next-paint']?.displayValue || 'N/A');
    console.log('CLS:', a['cumulative-layout-shift']?.displayValue);
    console.log('Performance:', r.categories.performance?.score * 100 + '%');
    console.log('SEO:', r.categories.seo?.score * 100 + '%');
  " 2>/dev/null
  rm -f lighthouse-report.json
fi
```

### Etape 7 : Couche GEO (visibilite dans les reponses IA)

GEO complete le SEO classique : les moteurs IA citent quelques sources par reponse, souvent hors du top 10 Google (ordre de grandeur issu d'etudes de marche non verifiees : ne pas citer de chiffre au client). Pour un artisan/TPE, etre LA reponse citee vaut mieux qu'un rang 4 Google.

#### 7a : Acces crawlers IA (prerequis absolu)

Trois familles de robots (ou jetons robots.txt), a NE JAMAIS confondre : chaque affirmation se prouve par le robot de SA famille.

| Famille | Robots ou jetons robots.txt | Ce qu'ils decident | Recommandation |
|---|---|---|---|
| Recherche (citation dans une reponse) | `OAI-SearchBot` (ChatGPT Search), `Claude-SearchBot` (recherche de Claude), `PerplexityBot` (Perplexity), `Applebot` (Siri, Spotlight, Safari), `Googlebot` (Google Search ; pour AI Overviews et AI Mode, voir aussi le reglage Search Console ci-dessous) | Si le site peut etre cite | **Autoriser** : un blocage exclut des reponses de recherche (OpenAI) ou reduit la visibilite (Anthropic) |
| Entrainement des modeles | `GPTBot` (OpenAI), `ClaudeBot` (Anthropic), `CCBot` (Common Crawl), `Applebot-Extended` (jeton Apple, pas un robot), `Google-Extended` (jeton Google, pas un robot : entrainement ET reponses sourcees de Gemini hors Search) | Si le contenu sert a entrainer un modele | Choix du client (licence de son contenu). Sans effet sur la citation, SAUF `Google-Extended` : le bloquer retire le site des reponses sourcees de l'app Gemini (sans effet sur Google Search ni AI Overviews) |
| A la demande d'un utilisateur | `ChatGPT-User`, `Claude-User`, `Perplexity-User` | L'utilisateur pose une question, le robot lit la page pour repondre et la citer | Autoriser ; ces robots peuvent ignorer robots.txt (OpenAI, Perplexity), le bloquer y a donc un effet limite |

Exemple d'erreur a eviter : « GPTBot est autorise, donc le site est visible dans ChatGPT » est FAUX (c'est `OAI-SearchBot` qui compte).

Sources officielles (a rouvrir si un robot nouveau apparait, jamais d'apres un outil tiers, meme populaire) :
- OpenAI : https://developers.openai.com/api/docs/bots
- Anthropic : https://support.claude.com/en/articles/8896518-does-anthropic-crawl-data-from-the-web-and-how-can-site-owners-block-the-crawler
- Perplexity : https://docs.perplexity.ai/guides/bots
- Google : https://developers.google.com/search/docs/crawling-indexing/overview-google-crawlers et https://developers.google.com/crawling/docs/google-extended
- Google, fonctions IA de la recherche : https://developers.google.com/search/docs/appearance/ai-features
- Apple : https://support.apple.com/en-us/119829
- Common Crawl (CCBot) : https://commoncrawl.org/ccbot

```bash
echo "--- GEO : acces crawlers IA ---"
# Source de verite = robots.txt SERVI. Sans site deploye : le fichier du repo
# (public/robots.txt statique, ou src/app/robots.ts / app/robots.ts genere par Next.js).
ROBOTS="$(mktemp)"
if [ -n "${SITE_URL:-}" ] && curl -sf "$SITE_URL/robots.txt" -o "$ROBOTS"; then
  echo "robots.txt lu sur le site deploye : $SITE_URL/robots.txt"
else
  for f in public/robots.txt src/app/robots.ts app/robots.ts; do
    [ -f "$PROJECT_DIR/$f" ] && cp "$PROJECT_DIR/$f" "$ROBOTS" && echo "robots lu dans le repo : $f (le servi peut differer : le verifier une fois deploye)" && break
  done
fi
if [ -s "$ROBOTS" ]; then
  for bot in OAI-SearchBot Claude-SearchBot PerplexityBot Applebot Googlebot; do
    grep -qi "$bot" "$ROBOTS" && echo "RECHERCHE: $bot mentionne : verifier qu'il n'est PAS en Disallow (bloque = exclu des reponses)"
  done
  for bot in GPTBot ClaudeBot CCBot Applebot-Extended; do
    grep -qi "$bot" "$ROBOTS" && echo "ENTRAINEMENT: $bot mentionne : choix de licence du client, sans effet sur la citation"
  done
  grep -qi "Google-Extended" "$ROBOTS" && echo "Google-Extended mentionne : bloque = hors des reponses sourcees de l'app Gemini (sans effet sur Google Search)"
  for bot in ChatGPT-User Claude-User Perplexity-User; do
    grep -qi "$bot" "$ROBOTS" && echo "A LA DEMANDE: $bot mentionne : a autoriser (ce robot peut ignorer robots.txt)"
  done
  echo "Relire les $(grep -ci "Disallow" "$ROBOTS") regles Disallow (un 'User-agent: *' + 'Disallow: /' bloque tout le monde)"
else
  echo "[skip-anomalie] aucun robots trouve (ni servi, ni public/robots.txt, ni robots.ts) : a signaler dans le rapport"
fi
rm -f "$ROBOTS"
```

Verification manuelle obligatoire (hors code, a reporter dans le rapport) :
- [ ] Site derriere Cloudflare : « Block AI Scrapers & Crawlers » est **OFF** (bloque en amont du serveur, invisible dans robots.txt : gotcha sites Frigg/web-factory derriere CDN)
- [ ] WAF / rate-limiting : les user-agents IA ne recoivent ni 403 ni JS challenge (un challenge = site invisible pour les moteurs IA)
- [ ] Search Console : le site est inclus dans les fonctions d'IA generative de la recherche (reglage « Search generative AI », pour AI Overviews et AI Mode) ; le rapport de performance IA generative donne les impressions mesurees

#### 7b : Contenu citable (leviers prouves, etude Princeton GEO)

```bash
echo "--- GEO : structure citable ---"
grep -rn "LocalBusiness" "$PROJECT_DIR/src/" 2>/dev/null | head -5  # vide = pas de fiche d'identite locale
grep -rn "FAQPage" "$PROJECT_DIR/src/" 2>/dev/null | head -5  # present = simple INFO (affichage retire par Google le 07/05/2026), ne pas demander de retrait
```

Checklist contenu, par page metier importante (relecture manuelle) :
- [ ] Chaque section repond a UNE question qu'un prospect poserait (titre H2/H3 = la question)
- [ ] Reponse directe dans les 2 premieres phrases de la section (les LLM extraient des passages, pas des pages)
- [ ] Statistiques chiffrees ET sourcees + citations d'expert nommees (leviers mis en avant par l'etude GEO de Princeton, arXiv 2311.09735)
- [ ] FAQ avec les vraies questions clients, ecrite en TEXTE visible (titre = la question, reponse juste dessous) : c'est le texte que les moteurs IA extraient, le balisage `FAQPage` n'apporte plus d'affichage Google
- [ ] Entites explicites en texte : nom, ville, metier, zone d'intervention (pas seulement dans les images/logo)

#### 7c : llms.txt : NON prioritaire (etat verifie 06/2026)

Une part infime du trafic des robots IA touche `/llms.txt` (mesures de tiers, ordre de grandeur non verifie : ne pas citer de chiffre) ; Google ne le supporte pas et ne le prevoit pas ; aucun engagement Anthropic/OpenAI/Perplexity. **Ne PAS le vendre comme levier GEO client.** Usage legitime restant : B2A (docs techniques consommees par des IDE/agents). A reevaluer si un moteur majeur s'engage officiellement.

Note : les longueurs de passage « ideales » (ex. 134 a 167 mots) diffusees par certains outils sont des heuristiques non publiees par les moteurs. Ne jamais les presenter comme une regle ni noter un site dessus.

#### 7d : Test de visibilite IA (gratuit, a refaire a J+30)

Poser 6 questions, telles qu'un prospect les taperait, dans ChatGPT, Perplexity, Google (AI Overviews / AI Mode) et Claude : compte neutre sans historique, recherche web activee, et noter le mode utilise (connecte ou non) :

1. Une question de marque : « [nom de l'entreprise] avis » ou « [nom] [ville] ».
2. Deux questions de besoin local : « [metier] [ville] », « meilleur [metier] pres de [ville] ».
3. Deux questions de probleme : la question concrete que le client se pose avant d'appeler (« combien coute [prestation] », « comment [probleme] »).
4. Une question de comparaison : « [nom] ou [concurrent connu] ».

| Question exacte | Moteur | Marque citee (oui/non) | Site cite (oui/non) | Sources citees a la place | Erreurs factuelles sur l'entreprise |
|---|---|---|---|---|---|

Regles d'honnetete : noter la date et le moteur de chaque reponse, copier les sources citees telles quelles, ne jamais extrapoler un « score de visibilite » a partir de 6 questions. Le tableau sert de point zero, le meme test est rejoue au recontrole J+30 (Etape 8).

#### 7e : Coherence de l'identite hors du site

Les moteurs IA croisent le site avec les fiches publiques. Relever pour chaque plateforme le nom, l'adresse, le telephone, les horaires et l'activite affiches :

| Plateforme | Presente (oui/non) | Nom | Adresse | Telephone | Horaires | Activite | Ecart avec le site |
|---|---|---|---|---|---|---|---|
| Google Business Profile | | | | | | | |
| Pages Jaunes | | | | | | | |
| Annuaire de l'entreprise (societe.com, Pappers) | | | | | | | |
| Reseaux sociaux (Facebook, Instagram, LinkedIn) | | | | | | | |
| Annuaires du metier | | | | | | | |

Toute contradiction (ancienne adresse, ancien numero, horaires differents) se range dans le rapport sous « Fiches hors site » avec la correction a faire. Ne rien affirmer sur une fiche non ouverte : la marquer « non verifiee ».

### Etape 8 : Rapport

Generer un rapport structure :

```
## Rapport SEO : [projet]

### Score global
- Performance : X% ou « non mesure (raison) »
- SEO Lighthouse : X% ou « non mesure (raison) »

### Couverture et limites
Ce qui a ete verifie (code, site deploye, robots, test 7d, fiches 7e) et ce qui ne l'a pas ete, avec la raison (site non deploye, acces Cloudflare non fourni...).

### Problemes critiques et ameliorations
| Constat | Correction | Effort | Ou | Comment verifier | Seuil |
|---|---|---|---|---|---|
| Page /services en noindex | Retirer la balise robots noindex | 5 min | src/app/services/page.tsx | `curl -sD - URL \| grep -i noindex` vide (balise ET en-tete X-Robots-Tag), puis inspection d'URL dans Search Console | URL indexee a l'inspection au recontrole J+30 (Google ne garantit aucun delai) |

Un constat sans colonne « Comment verifier » remplie n'entre pas dans le rapport. En cas de chute brutale, verifier d'abord https://status.search.google.com (incident ou mise a jour Google en cours) avant d'accuser le site.

### Fiches hors site
Contradictions relevees a l'etape 7e, avec la correction a faire.

### A confirmer par le client
Faits omis des fiches JSON-LD et du contenu faute de confirmation (prix, horaires, annee de creation, zone...).

### Recontrole a J+30 (date exacte)
Date : [JJ/MM/AAAA]. Rejouer Lighthouse, le test 7d et la colonne « Comment verifier » de chaque correction.

### Checklist
- [ ] Sitemap soumis a Google Search Console
- [ ] robots.txt correct
- [ ] Canonical URLs sur chaque page
- [ ] Meta title/description sur chaque page
- [ ] OpenGraph + Twitter cards
- [ ] Schema.org JSON-LD
- [ ] Core Web Vitals dans les seuils
- [ ] Images optimisees (next/image, WebP, alt)
- [ ] Pas de liens casses
- [ ] HTTPS + redirects 301

### Checklist GEO
- [ ] Robots de RECHERCHE IA non bloques (OAI-SearchBot, Claude-SearchBot, PerplexityBot, Applebot, Googlebot) : robots servi + Cloudflare/WAF verifies
- [ ] Reglage Search Console « Search generative AI » verifie (AI Overviews, AI Mode)
- [ ] Pages metier structurees question -> reponse (reponse dans les 2 premieres phrases)
- [ ] Stats sourcees + FAQ reelle en texte visible
- [ ] JSON-LD LocalBusiness limite aux faits confirmes par le client
- [ ] Entites (nom/ville/metier/zone) presentes en texte
- [ ] Test de visibilite 7d fait (point zero date)
- [ ] Fiches hors site 7e coherentes avec le site
```

## Stack SEO recommandee

**Gratuit (a deployer sur chaque projet web)**
- **Google Search Console** : impressions, clics, indexation, Core Web Vitals
- **Lighthouse CLI** : `npx lighthouse https://site.com --view` (LCP < 2.5s, INP < 200ms, CLS < 0.1)
- **next-sitemap** : `pnpm add next-sitemap` : sitemap.xml + robots.txt auto
- **Screaming Frog** : audit technique desktop, gratuit jusqu'a 500 URLs
- **Ahrefs Webmaster Tools** : backlinks gratuit (site propre uniquement)
- **Google Keyword Planner** / **Google Trends** : recherche mots-cles + tendances

**Payant (selon palier)**
- **SE Ranking** (~$44/mo) : keyword research, site audits, rank tracking, competitor analysis
- **Ahrefs** ($129/mo) : backlinks leader, Content Explorer
- **Surfer SEO** ($99/mo) : content score, NLP terms, optimisation redactionnelle

**GEO : gratuit, inclus dans tout site web-factory (cf Etape 7)**
- robots.txt ouvert aux robots de recherche IA + verification Cloudflare/WAF
- JSON-LD LocalBusiness aux faits confirmes + contenu structure question -> reponse
- Test de visibilite en 6 questions (7d) au rendu du rapport et a J+30

**GEO monitoring : a activer au 1er client payant, pas avant**
- **geo-aeo-tracker** (open-source, dashboard local, 6 modeles IA) : depend de l'API Bright Data (payante a l'usage) : cout reel a chiffrer avant adoption
- **SerpBear** (open-source) : rank tracking Google CLASSIQUE, pas du GEO : complement gratuit possible
- SaaS « Share of Model » (Profound, Otterly...) : seulement si volume multi-clients

## Regles

- Ne JAMAIS modifier de fichier sans demander (audit = lecture seule par defaut)
- Proposer les corrections sous forme de diff, attendre validation
- Toujours verifier si le site est deploye avant de lancer Lighthouse
- Pour les recommandations d'outils, voir la section « Stack SEO recommandee » ci-dessus
