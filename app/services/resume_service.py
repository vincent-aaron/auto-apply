"""Resume processing service"""

import os
from pathlib import Path
from typing import Optional, Dict, Any
import json
import re


class ResumeService:
    """Service for processing and extracting resume information"""
    
    def __init__(self):
        self.upload_dir = Path("uploads/resumes")
        self.upload_dir.mkdir(parents=True, exist_ok=True)
    
    async def process_resume(self, file_path: str, file_type: str) -> Optional[Dict[str, Any]]:
        """
        Process resume and extract information
        
        Args:
            file_path: Path to the resume file
            file_type: Type of file (pdf or docx)
        
        Returns:
            Extracted resume data or None if processing failed
        """
        try:
            if file_type.lower() == "pdf":
                return await self._process_pdf(file_path)
            elif file_type.lower() == "docx":
                return await self._process_docx(file_path)
            else:
                return None
        except Exception as e:
            print(f"Error processing resume: {e}")
            return None
    
    async def _process_pdf(self, file_path: str) -> Optional[Dict[str, Any]]:
        """Extract text from PDF file"""
        try:
            import PyPDF2
            with open(file_path, 'rb') as file:
                pdf_reader = PyPDF2.PdfReader(file)
                text = ""
                for page in pdf_reader.pages:
                    text += page.extract_text() + "\n"
            return {"raw_text": text}
        except Exception as e:
            print(f"Error processing PDF: {e}")
            return None
    
    async def _process_docx(self, file_path: str) -> Optional[Dict[str, Any]]:
        """Extract text from DOCX file"""
        try:
            from docx import Document
            doc = Document(file_path)
            text = "\n".join([para.text for para in doc.paragraphs])
            return {"raw_text": text}
        except Exception as e:
            print(f"Error processing DOCX: {e}")
            return None
    
    # Heading text (normalised) -> section key. Only short lines that look like a
    # heading count, so a sentence such as "Gained experience with APIs" is content.
    SECTION_HEADINGS = {
        "education": ("education", "educational background", "academic background", "academics"),
        "experience": ("experience", "work experience", "professional experience", "employment",
                       "employment history", "work history", "internship", "internships",
                       "internship experience", "relevant experience"),
        "skills": ("skills", "technical skills", "key skills", "core skills", "skills & tools",
                   "skills and tools", "tech stack", "technologies", "tools", "tools & technologies",
                   "tools and technologies", "competencies", "core competencies",
                   "skills & technologies", "skills and technologies", "programming languages"),
        "certifications": ("certifications", "certification", "certificates", "licenses",
                           "licenses & certifications", "licenses and certifications"),
        "languages": ("languages", "language", "spoken languages"),
        "projects": ("projects", "personal projects", "academic projects", "selected projects",
                     "project experience"),
    }
    _LABEL_WORDS = {"tools", "languages", "frameworks", "libraries", "databases", "technologies",
                    "other", "others", "soft skills", "technical skills", "platforms", "cloud"}
    _BULLET_CHARS = "•·▪●◦‣∙*-–—>"

    @classmethod
    def _heading_for(cls, line: str):
        """Return (section, inline_rest) if the line is a section heading, else (None, None)."""
        text = line.strip().strip(cls._BULLET_CHARS).strip()
        head, sep, rest = text.partition(":")
        key = re.sub(r"[^a-z& ]", "", head.lower()).strip()
        key = re.sub(r"\s+", " ", key)
        if not key or len(key) > 40:
            return None, None
        for section, names in cls.SECTION_HEADINGS.items():
            if key in names:
                # "Skills" on its own line, or "Skills: Python, SQL" inline
                if sep or len(text.split()) <= 4:
                    return section, rest.strip() if sep else ""
        return None, None

    @classmethod
    def split_skill_items(cls, line: str) -> list:
        """Split a skills line such as "Languages: Python, JavaScript; SQL | Git"."""
        text = line.strip().lstrip(cls._BULLET_CHARS).strip()
        # Drop a sub-label like "Programming Languages:" or "Frameworks -"
        if ":" in text:
            label, _, rest = text.partition(":")
            if len(label.split()) <= 4 and rest.strip():
                text = rest
        parts = re.split(r"\s*(?:,|;|\||•|·|▪|●|◦|\t|\s{3,}|\s[-–—]\s)\s*", text)
        items = []
        for p in parts:
            p = p.strip().strip(cls._BULLET_CHARS + ".").strip()
            p = re.sub(r"^(?:and|&)\s+", "", p, flags=re.IGNORECASE)
            if p and len(p) <= 50 and p.lower() not in cls._LABEL_WORDS:
                items.append(p)
        return items

    def extract_sections(self, raw_text: str) -> Dict[str, Any]:
        """
        Extract structured sections from resume text (deterministic, no AI).

        * Section headings are short lines like "Skills", "Technical Skills:" or
          "Skills: Python, SQL" (inline). Longer sentences are treated as content.
        * Skills are split on commas, semicolons, pipes, bullets and tabs, so
          "Python, JavaScript, SQL" becomes three skills.
        """
        sections = {key: [] for key in self.SECTION_HEADINGS}
        current = None

        for line in (raw_text or "").splitlines():
            if not line.strip():
                continue
            section, inline = self._heading_for(line)
            # Inside Skills, "Languages: Python, Java" / "Tools: Git" are sub-labels, not new sections
            if section in ("languages", "skills") and current == "skills" and inline:
                self._add_line(sections, "skills", inline)
                continue
            if section:
                current = section
                if inline:
                    self._add_line(sections, current, inline)
                continue
            if current:
                self._add_line(sections, current, line)

        # De-duplicate skills case-insensitively, keeping order
        seen, skills = set(), []
        for s in sections["skills"]:
            if s.lower() not in seen:
                seen.add(s.lower())
                skills.append(s)
        sections["skills"] = skills

        return {key: json.dumps(value) for key, value in sections.items()}

    def _add_line(self, sections: Dict[str, list], section: str, line: str) -> None:
        if section in ("skills", "languages"):
            sections[section].extend(self.split_skill_items(line))
        else:
            cleaned = line.strip().lstrip(self._BULLET_CHARS).strip()
            if cleaned:
                sections[section].append(cleaned)


resume_service = ResumeService()
