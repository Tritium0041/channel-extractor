from __future__ import annotations

import json
from pathlib import Path
import zipfile

from .utils import safe_slug


class JobStorage:
    def __init__(self, jobs_dir: Path) -> None:
        self.jobs_dir = jobs_dir

    def ensure_job_dirs(self, job_id: str) -> Path:
        job_dir = self.job_dir(job_id)
        (job_dir / "raw").mkdir(parents=True, exist_ok=True)
        (job_dir / "clean").mkdir(parents=True, exist_ok=True)
        (job_dir / "export").mkdir(parents=True, exist_ok=True)
        return job_dir

    def job_dir(self, job_id: str) -> Path:
        return self.jobs_dir / job_id

    def channel_manifest_path(self, job_id: str) -> Path:
        return self.job_dir(job_id) / "channel.json"

    def videos_manifest_path(self, job_id: str) -> Path:
        return self.job_dir(job_id) / "videos.json"

    def raw_transcript_path(self, job_id: str, video_id: str) -> Path:
        return self.job_dir(job_id) / "raw" / f"{video_id}.json"

    def clean_json_path(self, job_id: str, video_id: str) -> Path:
        return self.job_dir(job_id) / "clean" / f"{video_id}.json"

    def clean_markdown_path(self, job_id: str, video_id: str) -> Path:
        return self.job_dir(job_id) / "clean" / f"{video_id}.md"

    def export_zip_path(self, job_id: str, channel_title: str | None) -> Path:
        slug = safe_slug(channel_title or job_id)
        return self.job_dir(job_id) / "export" / f"{slug}-{job_id[:8]}.zip"

    def handbook_root_dir(self, job_id: str) -> Path:
        return self.job_dir(job_id) / "handbook"

    def handbook_manifest_path(self, job_id: str) -> Path:
        return self.handbook_root_dir(job_id) / "manifest.json"

    def handbook_index_path(self, job_id: str) -> Path:
        return self.handbook_root_dir(job_id) / "INDEX.md"

    def handbook_guide_path(self, job_id: str) -> Path:
        return self.handbook_root_dir(job_id) / "GUIDE.md"

    def handbook_category_dir(self, job_id: str, category_slug: str) -> Path:
        return self.handbook_root_dir(job_id) / "categories" / safe_slug(category_slug or "overview")

    def handbook_category_path(self, job_id: str, category_slug: str) -> Path:
        return self.handbook_category_dir(job_id, category_slug) / "CATEGORY.md"

    def handbook_entry_path(self, job_id: str, category_slug: str, entry_slug: str) -> Path:
        return self.handbook_category_dir(job_id, category_slug) / f"{safe_slug(entry_slug or 'entry')}.md"

    def handbook_glossary_path(self, job_id: str) -> Path:
        return self.handbook_root_dir(job_id) / "references" / "glossary.md"

    def handbook_source_index_path(self, job_id: str) -> Path:
        return self.handbook_root_dir(job_id) / "references" / "source_index.md"

    def handbook_evidence_path(self, job_id: str, video_id: str) -> Path:
        return self.handbook_root_dir(job_id) / "evidence" / f"{video_id}.md"

    def handbook_entry_skill_path(self, job_id: str) -> Path:
        return self.handbook_root_dir(job_id) / "entry_skill" / "SKILL.md"

    def write_json(self, path: Path, payload: object) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return path

    def write_text(self, path: Path, content: str) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def read_json(self, path: Path) -> object:
        return json.loads(path.read_text(encoding="utf-8"))

    def read_optional_json(self, path: Path) -> object | None:
        if not path.exists():
            return None
        return self.read_json(path)

    def build_export_zip(
        self,
        job_id: str,
        *,
        channel_title: str | None,
        raw_paths: list[Path],
        clean_json_paths: list[Path],
        clean_markdown_paths: list[Path],
    ) -> Path:
        archive_path = self.export_zip_path(job_id, channel_title)
        archive_path.parent.mkdir(parents=True, exist_ok=True)
        prefix = archive_path.stem
        with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            manifest_paths = [
                self.channel_manifest_path(job_id),
                self.videos_manifest_path(job_id),
            ]
            for manifest in manifest_paths:
                if manifest.exists():
                    archive.write(manifest, arcname=f"{prefix}/{manifest.name}")
            for source_path in raw_paths:
                if source_path.exists():
                    archive.write(source_path, arcname=f"{prefix}/raw/{source_path.name}")
            for source_path in clean_json_paths:
                if source_path.exists():
                    archive.write(source_path, arcname=f"{prefix}/clean/{source_path.name}")
            for source_path in clean_markdown_paths:
                if source_path.exists():
                    archive.write(source_path, arcname=f"{prefix}/clean/{source_path.name}")
            handbook_dir = self.handbook_root_dir(job_id)
            if handbook_dir.exists():
                for source_path in handbook_dir.rglob("*"):
                    if source_path.is_file():
                        relative_path = source_path.relative_to(handbook_dir)
                        archive.write(source_path, arcname=f"{prefix}/handbook/{relative_path}")
        return archive_path
