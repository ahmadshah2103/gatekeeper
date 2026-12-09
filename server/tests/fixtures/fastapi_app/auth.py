"""Scanner fixture: token login. main.py does not mount it, so the route adapters never see it."""

from fastapi import APIRouter, Depends
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm

oauth2 = OAuth2PasswordBearer(tokenUrl="/auth/token")
router = APIRouter(prefix="/auth")


@router.post("/token")
def login(form: OAuth2PasswordRequestForm = Depends()):
	return {"access_token": form.username, "token_type": "bearer"}
