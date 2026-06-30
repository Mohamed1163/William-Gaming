# Evento — Historical Events Mobile App

## Overview
Evento is a multilingual (EN / AR / FR / ES / PT) educational mobile app cataloguing the most important events, people, religions, sports, wars, inventions, independences and discoveries from the dawn of life on Earth to today. Built with Expo (React Native) and FastAPI + MongoDB.

## Goals
- Make the entirety of human (and pre-human) history browseable from a phone with a premium editorial feel.
- Free tier: title, summary, "On This Day" previews, likes, read comments, browse countries & timeline.
- Premium tier: full story for every event, image gallery, comment, AI-generated long-form stories.

## Eras (6)
| key | range |
|---|---|
| `prehistoric` | 3.8 Bya → 2.5 Mya (origin of life, dinosaurs, K-Pg extinction) |
| `primeval` | 2.5 Mya → 10,000 BC (Lucy, fire, Lascaux, agriculture) |
| `ancient` | 10,000 BC → 500 CE (prophets, Greco-Roman, Confucius, Buddha) |
| `medieval` | 500 → 1500 CE (Charlemagne, Saladin, Mongols, Ibn Khaldun) |
| `modern` | 1500 → 1900 (Reformation, Revolutions, inventions) |
| `contemporary` | 1900 → present (World Wars, independences, tech) |

## Categories
- `history` — wars, civilizations, events
- `figure` — historical persons (Sahaba, philosophers, scientists, artists)
- `religion` — religious narratives and milestones
- `sports` — clubs founded, World Cups, Olympics, legends

## Tech Stack
- Frontend: Expo SDK 54, expo-router, expo-image, react-native-safe-area-context, expo-haptics
- Backend: FastAPI, Motor (MongoDB async), PyJWT, bcrypt, emergentintegrations (Claude Sonnet 4.6 / Nano Banana)
- Storage: MongoDB (collections: users, countries, events, comments, likes)
- Auth: JWT email/password (bcrypt). SecureStore on client.
- AI: Claude Sonnet 4.6 (via Emergent LLM Key) for story generation + admin bulk event seeding.

## Pricing (Stripe — MOCKED in MVP)
- Monthly €6.99, Yearly €59.99 (save 28%)
- 7-day free trial (flips `subscription_status = trialing` in DB)
- Payment methods exposed: card, PayPal, BLIK, bank account

## Seeded data
- 67 countries (multilingual names + region + flagcdn flag)
- 129 hand-curated events spanning all 6 eras
- Includes: Sahaba (Abu Bakr, Umar, Uthman, Ali, Bilal, Khadijah, Aisha, Khalid ibn al-Walid), Arab scholars (Ibn Sina, Ibn Rushd, Ibn Khaldun, Al-Khwarizmi, Al-Ghazali, Al-Razi, Al-Biruni, Ibn al-Haytham, Al-Farabi, Ibn Battuta, Saladin, Harun al-Rashid), Arab poets (Imru' al-Qais, Al-Mutanabbi, Abu Nuwas, Al-Khansa, Darwish, Mahfouz, Gibran), Greek philosophers (Socrates, Plato, Aristotle, Pythagoras, Epicurus, Heraclitus, Diogenes), 30+ country independences.

## Admin Tools
- In-app CRUD for events (admin@chronicle.app)
- AI Bulk Generation endpoint `POST /api/admin/generate-events` to scale toward 10,000+ events on demand (country × era × category × count up to 50).

## Mocked / Out-of-scope
- Stripe checkout + webhooks (DB-flag mock)
- Facebook & Phone-OTP auth (deferred)
- Gemini Nano Banana image generation per event (deferred — currently uses curated/free images)
