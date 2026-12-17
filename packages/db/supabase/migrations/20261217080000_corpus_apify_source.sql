-- Pattern library: public Reels collected through the Apify Instagram Scraper (media.corpus.apify), kept apart
-- from Graph API rows by their own source value. Scraped rows expire after CORPUS_APIFY_RAW_TTL_DAYS.
alter table public.public_videos drop constraint public_videos_source_check;
alter table public.public_videos add constraint public_videos_source_check check (
  source in ('yt_search', 'yt_channel', 'ig_hashtag_top', 'ig_business_discovery', 'apify_ig_profile', 'manual')
);
