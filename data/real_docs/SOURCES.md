# Real-world test documents

Used only to test retrieval on longer, messier, real documents. The document files are NOT committed (see .gitignore).

## Set 1 (used): GitHub site policies, licence CC0

Source: https://github.com/github/site-policy (folder `Policies`), commit `b9578b546d2506febda1da2cd7431644d58e512c`, dated 2026-05-29.
Licence: CC0 1.0 Universal (public domain dedication), see LICENSE.md in that repository.
The files are the repository's Markdown, copied unchanged and saved with a .txt extension (so the YAML header lines at the top are still there, which is realistic).

| Saved as | Original file in `Policies/` | Approx. chunks |
|---|---|---|
| github_terms_of_service.txt | github-terms/github-terms-of-service.md | 82 |
| github_privacy_statement.txt | privacy-policies/github-general-privacy-statement.md | 73 |
| github_dmca_takedown_policy.txt | content-removal-policies/dmca-takedown-policy.md | 37 |
| github_cookies.txt | privacy-policies/github-cookies.md | 26 |
| github_acceptable_use_policies.txt | acceptable-use-policies/github-acceptable-use-policies.md | 21 |
| github_community_guidelines.txt | github-terms/github-community-guidelines.md | 18 |

What this set does NOT test: PDF layout (columns, headers, footers) and scanned pages. It tests size (257 chunks against 36), real legal wording, long tables (the cookie list) and repeated near-identical sections.

## Set 2 (not used yet): US FTC publications

ftc.gov could not be reached from the tools used to build this project. The FTC website policy says most of its material is public domain (17 U.S.C. 105), see https://www.ftc.gov/policy-notices/website-policy. If you want real PDFs later, download them yourself:

- https://www.ftc.gov/system/files/documents/plain-language/pdf-0136_proteting-personal-information.pdf (36 pages)
- https://www.ftc.gov/system/files/documents/plain-language/bus41-dot-com-disclosures-information-about-online-advertising.pdf (March 2013)
- https://www.ftc.gov/system/files/documents/plain-language/1001a-influencer-guide-508_1.pdf (8 pages)
