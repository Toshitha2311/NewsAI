"""
NewsAI FastAPI Backend
======================
Requirements:
  pip install fastapi uvicorn sqlalchemy psycopg2-binary python-jose[cryptography] passlib[bcrypt] httpx python-multipart python-dotenv google-generativeai

Run:
  uvicorn newsai_backend:app --reload --port 8000
"""

from fastapi import FastAPI, HTTPException, Depends, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from pydantic import BaseModel, EmailStr
from typing import Optional, List
from datetime import datetime, timedelta
from jose import JWTError, jwt
from passlib.context import CryptContext
from sqlalchemy import create_engine, Column, String, Integer, Boolean, DateTime, Text, JSON
from sqlalchemy.orm import sessionmaker, Session, declarative_base
import httpx, os, json, google.generativeai as genai
from dotenv import load_dotenv

load_dotenv()

# ── CONFIG ──────────────────────────────────────────────────────────────────
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://toshitha:news123@localhost:5432/news_ai")
NEWS_API_KEY  = os.getenv("NEWS_API_KEY", "f2248cbac3e65cedb7f6fa040912b43b")
GEMINI_KEY    = os.getenv("GEMINI_API_KEY", "AIzaSyAW2SVV5rylG40Q57Q6YJXp6xmAC_QiDFc")
SECRET_KEY    = os.getenv("SECRET_KEY", "newsai-super-secret-key-2025")
ALGORITHM     = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24 * 7  # 7 days
NEWS_BASE     = "https://newsapi.org/v2"

genai.configure(api_key=GEMINI_KEY)
model = genai.GenerativeModel("gemini-2.5-flash")

# ── DATABASE ─────────────────────────────────────────────────────────────────
engine = create_engine(DATABASE_URL)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

class User(Base):
    __tablename__ = "users"
    id            = Column(Integer, primary_key=True, index=True)
    name          = Column(String(100), nullable=False)
    email         = Column(String(200), unique=True, index=True, nullable=False)
    hashed_pass   = Column(String(300), nullable=False)
    lang          = Column(String(10), default="en")
    theme         = Column(String(10), default="dark")
    is_active     = Column(Boolean, default=True)
    created_at    = Column(DateTime, default=datetime.utcnow)

class SavedArticle(Base):
    __tablename__ = "saved_articles"
    id         = Column(Integer, primary_key=True, index=True)
    user_id    = Column(Integer, index=True)
    title      = Column(String(500))
    description= Column(Text)
    url        = Column(String(1000))
    source_name= Column(String(200))
    category   = Column(String(50))
    image_url  = Column(String(1000), nullable=True)
    published_at= Column(String(100), nullable=True)
    saved_at   = Column(DateTime, default=datetime.utcnow)

class ChatHistory(Base):
    __tablename__ = "chat_history"
    id         = Column(Integer, primary_key=True, index=True)
    user_id    = Column(Integer, index=True)
    role       = Column(String(10))  # user | ai
    message    = Column(Text)
    lang       = Column(String(10), default="en")
    created_at = Column(DateTime, default=datetime.utcnow)

class UserPreference(Base):
    __tablename__ = "user_preferences"
    id         = Column(Integer, primary_key=True, index=True)
    user_id    = Column(Integer, unique=True, index=True)
    preferred_categories = Column(JSON, default=list)
    preferred_sources    = Column(JSON, default=list)
    notifications_on     = Column(Boolean, default=True)
    updated_at           = Column(DateTime, default=datetime.utcnow)

Base.metadata.create_all(bind=engine)

# ── AUTH ──────────────────────────────────────────────────────────────────────
pwd_context = CryptContext(schemes=["sha256_crypt"], deprecated="auto")
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")

def hash_password(pw: str): return pwd_context.hash(pw)
def verify_password(plain: str, hashed: str): return pwd_context.verify(plain, hashed)

def create_token(data: dict, expires_minutes: int = ACCESS_TOKEN_EXPIRE_MINUTES):
    to_encode = data.copy()
    to_encode.update({"exp": datetime.utcnow() + timedelta(minutes=expires_minutes)})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)

def get_db():
    db = SessionLocal()
    try: yield db
    finally: db.close()

def get_current_user(token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)):
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        email: str = payload.get("sub")
        if not email: raise HTTPException(status_code=401, detail="Invalid token")
    except JWTError:
        raise HTTPException(status_code=401, detail="Invalid token")
    user = db.query(User).filter(User.email == email).first()
    if not user: raise HTTPException(status_code=401, detail="User not found")
    return user

# ── SCHEMAS ────────────────────────────────────────────────────────────────────
class SignupRequest(BaseModel):
    name: str
    email: str
    password: str
    lang: Optional[str] = "en"

class LoginResponse(BaseModel):
    access_token: str
    token_type: str
    user: dict

class ChatRequest(BaseModel):
    message: str
    lang: Optional[str] = "en"
    history: Optional[List[dict]] = []

class SaveArticleRequest(BaseModel):
    title: str
    description: Optional[str] = ""
    url: str
    source_name: Optional[str] = "Unknown"
    category: Optional[str] = "general"
    image_url: Optional[str] = None
    published_at: Optional[str] = None

class UpdatePrefsRequest(BaseModel):
    lang: Optional[str] = None
    theme: Optional[str] = None
    preferred_categories: Optional[List[str]] = None

# ── APP ────────────────────────────────────────────────────────────────────────
app = FastAPI(title="NewsAI API", version="1.0.0", description="Multilingual AI News Platform")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/")
def root():
    return {"message": "NewsAI API v1.0 🚀", "docs": "/docs", "status": "running"}

# ── AUTH ROUTES ────────────────────────────────────────────────────────────────
@app.post("/auth/signup")
async def signup(req: SignupRequest, db: Session = Depends(get_db)):
    if db.query(User).filter(User.email == req.email).first():
        raise HTTPException(400, "Email already registered")
    user = User(
        name=req.name, email=req.email,
        hashed_pass=hash_password(req.password),
        lang=req.lang
    )
    db.add(user); db.commit(); db.refresh(user)
    # Create default preferences
    pref = UserPreference(user_id=user.id, preferred_categories=["All"], preferred_sources=[])
    db.add(pref); db.commit()
    token = create_token({"sub": user.email})
    return {"access_token": token, "token_type": "bearer",
            "user": {"id": user.id, "name": user.name, "email": user.email, "lang": user.lang}}

@app.post("/auth/login")
async def login(form: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == form.username).first()
    if not user or not verify_password(form.password, user.hashed_pass):
        raise HTTPException(401, "Incorrect email or password")
    token = create_token({"sub": user.email})
    return {"access_token": token, "token_type": "bearer",
            "user": {"id": user.id, "name": user.name, "email": user.email, "lang": user.lang, "theme": user.theme}}

@app.get("/auth/me")
def me(user: User = Depends(get_current_user)):
    return {"id": user.id, "name": user.name, "email": user.email, "lang": user.lang, "theme": user.theme}

# ── NEWS ROUTES ────────────────────────────────────────────────────────────────
LANG_NEWS_QUERY = {
    "hi": "India Hindi samachaar",
    "te": "India Telugu news Andhra Telangana",
    "ta": "India Tamil Nadu news",
    "bn": "India Bengali news West Bengal",
    "ml": "India Kerala Malayalam news",
    "en": "India"
}

@app.get("/news/top-headlines")
async def top_headlines(country: str = "in", category: str = "", page_size: int = 20,
                        user: User = Depends(get_current_user)):
    params = {"country": country, "pageSize": page_size, "apiKey": NEWS_API_KEY}
    if category and category.lower() not in ["all", ""]:
        params["category"] = category.lower()
    
    try:
        async with httpx.AsyncClient() as client:
            r = await client.get(f"{NEWS_BASE}/top-headlines", params=params, timeout=10)
        data = r.json()
        if data.get("status") == "error":
            raise HTTPException(400, data.get("message", "News API error"))
        articles = [a for a in data.get("articles", []) if a.get("title") and a["title"] != "[Removed]"]
        return {"articles": articles, "total": len(articles), "category": category or "All"}
    except Exception as e:
        # Mock data for demo purposes when NewsAPI fails
        print(f"NewsAPI Error: {e}")
        mock_articles = [
            {
                "title": "📰 Demo: India Tech Summit 2025 Announced",
                "description": "Annual technology summit to showcase AI innovations and digital transformation initiatives across India. Major tech companies expected to participate.",
                "url": "https://example.com/tech-summit-2025",
                "source": {"name": "Demo Tech News"},
                "publishedAt": "2025-03-20T10:00:00Z",
                "category": category or "general"
            },
            {
                "title": "🏏️ Demo: Cricket World Cup Schedule Released", 
                "description": "ICC announces complete schedule for Cricket World Cup 2025 with India playing opening match against traditional rivals.",
                "url": "https://example.com/cricket-world-cup",
                "source": {"name": "Demo Sports Daily"},
                "publishedAt": "2025-03-20T09:30:00Z",
                "category": category or "general"
            },
            {
                "title": "💰 Demo: Stock Market Hits Record High",
                "description": "Sensex crosses 85,000 mark for first time driven by strong foreign investment and positive economic indicators.",
                "url": "https://example.com/sensex-record",
                "source": {"name": "Demo Financial Times"},
                "publishedAt": "2025-03-20T08:45:00Z",
                "category": category or "general"
            }
        ]
        return {"articles": mock_articles, "total": len(mock_articles), "category": category or "All", "note": "Using demo data - NewsAPI key invalid"}

@app.get("/news/search")
async def search_news(q: str, lang: str = "en", sort_by: str = "publishedAt",
                      page_size: int = 20, user: User = Depends(get_current_user)):
    lang_extra = LANG_NEWS_QUERY.get(lang, "India")
    query = f"{q} {lang_extra}" if lang != "en" else q
    params = {"q": query, "language": "en", "sortBy": sort_by,
              "pageSize": page_size, "apiKey": NEWS_API_KEY}
    async with httpx.AsyncClient() as client:
        r = await client.get(f"{NEWS_BASE}/everything", params=params, timeout=10)
    data = r.json()
    articles = [a for a in data.get("articles", []) if a.get("title") and a["title"] != "[Removed]"]
    return {"articles": articles, "total": len(articles), "query": q}

@app.get("/news/trending")
async def trending(user: User = Depends(get_current_user)):
    params = {"q": "India trending 2025", "language": "en", "sortBy": "popularity",
              "pageSize": 10, "apiKey": NEWS_API_KEY}
    async with httpx.AsyncClient() as client:
        r = await client.get(f"{NEWS_BASE}/everything", params=params, timeout=10)
    data = r.json()
    articles = [a for a in data.get("articles", []) if a.get("title") and a["title"] != "[Removed]"]
    return {"articles": articles[:10]}

# ── AI ROUTES ──────────────────────────────────────────────────────────────────
LANG_NAMES = {"en":"English","hi":"Hindi","te":"Telugu","ta":"Tamil","bn":"Bengali","ml":"Malayalam"}

@app.post("/ai/chat")
async def ai_chat(req: ChatRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    lang_name = LANG_NAMES.get(req.lang or user.lang, "English")
    system_prompt = f"""You are NewsAI, an advanced conversational AI assistant like ChatGPT. You are helpful, harmless, honest, and engaging.
Always respond in {lang_name}. Be natural, conversational, and friendly. Use emojis occasionally to be more approachable.
Provide comprehensive, well-structured responses. When given news context, incorporate it naturally into your response.
Avoid being overly formal - be helpful and conversational. Break down complex topics into clear, digestible points.
Today's date: {datetime.now().strftime('%B %d, %Y')}. Format responses clearly with paragraphs and bullet points when appropriate."""

    # Fetch relevant news for context
    news_context = ""
    try:
        async with httpx.AsyncClient() as client:
            r = await client.get(f"{NEWS_BASE}/everything",
                params={"q": req.message[:50], "language": "en", "sortBy": "relevancy",
                        "pageSize": 5, "apiKey": NEWS_API_KEY}, timeout=8)
            nd = r.json()
            articles = [a for a in nd.get("articles",[]) if a.get("title") and a["title"]!="[Removed]"][:4]
            if articles:
                news_context = "\n\nRecent news context:\n" + "\n".join(
                    f"{i+1}. {a['title']} - {a.get('description','')} ({a['source']['name']})"
                    for i,a in enumerate(articles)
                )
    except: pass

    # Build chat history for Gemini with better context
    history = []
    # Include recent conversation context
    for h in (req.history or [])[-8:]:
        history.append({"role": h.get("role","user"), "parts": [{"text": h.get("content", h.get("text",""))}]})
    
    # Add system message for better context
    history.insert(0, {"role": "user", "parts": [{"text": f"Current date: {datetime.now().strftime('%B %d, %Y')}"}]})
    
    full_message = req.message + news_context
    
    try:
        # Enhanced prompt for more natural responses
        enhanced_prompt = system_prompt + f"""
        
        Recent conversation context:
        {chr(10).join([f"{i+1}. {h.get('content', '')}" for i, h in enumerate(history[-5:])])}
        
        Current user message: {req.message}
        
        Please provide a helpful, conversational response that:
        - Directly addresses the user's question
        - Incorporates news context naturally if available
        - Uses friendly, approachable tone
        - Is well-structured with paragraphs or bullet points
        - Includes relevant emojis when appropriate
        """
        
        chat = model.start_chat(history=history)
        response = chat.send_message([{"text": enhanced_prompt}])
        reply = response.text
    except Exception as e:
        reply = f"I apologize, I encountered an error: {str(e)}. Please try again."

    # Save to chat history
    db.add(ChatHistory(user_id=user.id, role="user", message=req.message, lang=req.lang or user.lang))
    db.add(ChatHistory(user_id=user.id, role="ai", message=reply, lang=req.lang or user.lang))
    db.commit()

    return {"reply": reply, "lang": req.lang, "articles": articles if news_context else []}

@app.post("/ai/summarize")
async def summarize_article(req: dict, user: User = Depends(get_current_user)):
    title = req.get("title","")
    description = req.get("description","")
    lang_name = LANG_NAMES.get(req.get("lang", user.lang), "English")
    prompt = f"Summarize this news article in 4-5 bullet points in {lang_name}:\nTitle: {title}\nContent: {description}"
    try:
        response = model.generate_content(prompt)
        return {"summary": response.text, "title": title}
    except Exception as e:
        raise HTTPException(500, f"Summarization failed: {str(e)}")

@app.get("/ai/chat-history")
def get_chat_history(limit: int = 50, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    history = db.query(ChatHistory).filter(ChatHistory.user_id == user.id).order_by(
        ChatHistory.created_at.desc()).limit(limit).all()
    return [{"role": h.role, "message": h.message, "lang": h.lang, "time": str(h.created_at)} for h in reversed(history)]

# ── SAVED ARTICLES ─────────────────────────────────────────────────────────────
@app.post("/saved/add")
def save_article(req: SaveArticleRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    existing = db.query(SavedArticle).filter(SavedArticle.user_id==user.id, SavedArticle.url==req.url).first()
    if existing:
        raise HTTPException(400, "Article already saved")
    article = SavedArticle(user_id=user.id, **req.dict())
    db.add(article); db.commit(); db.refresh(article)
    return {"message": "Article saved", "id": article.id}

@app.delete("/saved/{article_id}")
def remove_saved(article_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    a = db.query(SavedArticle).filter(SavedArticle.id==article_id, SavedArticle.user_id==user.id).first()
    if not a: raise HTTPException(404, "Article not found")
    db.delete(a); db.commit()
    return {"message": "Article removed"}

@app.get("/saved/list")
def list_saved(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    articles = db.query(SavedArticle).filter(SavedArticle.user_id==user.id).order_by(
        SavedArticle.saved_at.desc()).all()
    return [{"id":a.id,"title":a.title,"description":a.description,"url":a.url,
             "source":{"name":a.source_name},"category":a.category,
             "urlToImage":a.image_url,"publishedAt":a.published_at,"savedAt":str(a.saved_at)} for a in articles]

# ── USER PREFERENCES ────────────────────────────────────────────────────────────
@app.put("/user/preferences")
def update_prefs(req: UpdatePrefsRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if req.lang: user.lang = req.lang
    if req.theme: user.theme = req.theme
    db.commit()
    if req.preferred_categories:
        pref = db.query(UserPreference).filter(UserPreference.user_id==user.id).first()
        if pref:
            pref.preferred_categories = req.preferred_categories
            pref.updated_at = datetime.utcnow()
        else:
            db.add(UserPreference(user_id=user.id, preferred_categories=req.preferred_categories))
        db.commit()
    return {"message": "Preferences updated", "lang": user.lang, "theme": user.theme}

@app.get("/user/preferences")
def get_prefs(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    pref = db.query(UserPreference).filter(UserPreference.user_id==user.id).first()
    return {
        "lang": user.lang, "theme": user.theme,
        "preferred_categories": pref.preferred_categories if pref else ["All"],
        "notifications_on": pref.notifications_on if pref else True
    }

# ── CREATE TABLES ───────────────────────────────────────────────────────────────
Base.metadata.create_all(bind=engine)

# ── RUN SERVER ───────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import uvicorn
    uvicorn.run("newsai_backend:app", host="0.0.0.0", port=8000, reload=True)
