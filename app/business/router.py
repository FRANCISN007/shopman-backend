from fastapi import APIRouter, Depends, HTTPException, status, Query
from sqlalchemy.orm import Session
from typing import List, Optional
from datetime import datetime, timezone
from sqlalchemy import func

from app.users.auth import get_current_user
from app.users.schemas import UserDisplaySchema
from app.license import models as license_models
from app.database import get_db
from app.business import models, schemas
from app.users.permissions import role_required


router = APIRouter()


def get_latest_license(db: Session, business_id: int):
    return (
        db.query(license_models.LicenseKey)
        .filter(
            license_models.LicenseKey.business_id == business_id
        )
        .order_by(
            license_models.LicenseKey.expiration_date.desc()
        )
        .first()
    )


def is_license_valid(license_record, current_time=None):
    """
    A license is valid only when:
    1. A license record exists.
    2. Its database is_active flag is True.
    3. Its expiry date has not passed.

    Database timestamps created with datetime.utcnow()
    are treated as UTC.
    """
    if not license_record or not license_record.is_active:
        return False

    if not license_record.expiration_date:
        return False

    if current_time is None:
        current_time = datetime.now(timezone.utc)

    expiry = license_record.expiration_date

    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    else:
        expiry = expiry.astimezone(timezone.utc)

    return expiry >= current_time


def business_to_dict(business, latest_license, current_time):
    return {
        "id": business.id,
        "name": business.name,
        "address": business.address,
        "phone": business.phone,
        "email": business.email,
        "owner_username": business.owner_username,
        "created_at": business.created_at,
        "license_active": is_license_valid(
            latest_license,
            current_time
        ),
        "expiration_date": (
            latest_license.expiration_date
            if latest_license else None
        ),
    }




# -------------------------------
# CREATE BUSINESS - ONLY SUPER ADMIN
# -------------------------------

@router.post("/", response_model=schemas.BusinessOut, status_code=201)
def create_business(
    business_in: schemas.BusinessCreate,
    db: Session = Depends(get_db),
    current_user: UserDisplaySchema = Depends(
        role_required(["super_admin"], bypass_admin=False)
    )
):
    """
    Super admin creates a new business.
    """

    existing = db.query(models.Business).filter(
        models.Business.name == business_in.name.strip()
    ).first()

    if existing:
        raise HTTPException(
            status_code=400,
            detail="Business name already exists"
        )

    existing_owner = db.query(models.Business).filter(
        models.Business.owner_username == business_in.owner_username.strip()
    ).first()

    if existing_owner:
        raise HTTPException(
            status_code=400,
            detail="This username is already used as owner for another business"
        )

    business = models.Business(
        name=business_in.name.strip(),
        address=business_in.address,
        phone=business_in.phone,
        email=business_in.email,
        owner_username=business_in.owner_username.strip()
    )

    db.add(business)
    db.commit()
    db.refresh(business)

    latest_license = get_latest_license(db, business.id)

    return business_to_dict(
        business,
        latest_license,
        datetime.now(timezone.utc)
    )





@router.get("/", response_model=schemas.BusinessListResponse)
def list_businesses(
    active: Optional[bool] = Query(None),
    name: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_user: UserDisplaySchema = Depends(
        role_required(["super_admin", "admin"])
    )
):
    roles = set(current_user.roles)
    current_time = datetime.now(timezone.utc)

    if "super_admin" in roles:

        query = db.query(models.Business)

        if name:
            query = query.filter(
                func.lower(models.Business.name).ilike(
                    f"%{name.lower().strip()}%"
                )
            )

        query = query.order_by(
            models.Business.created_at.desc()
        )

        businesses = query.all()

    else:
        business = db.query(models.Business).filter(
            models.Business.id == current_user.business_id
        ).first()

        businesses = [business] if business else []

    enriched = []

    for biz in businesses:

        latest_license = get_latest_license(
            db,
            biz.id
        )

        license_active = is_license_valid(
            latest_license,
            current_time
        )

        # Apply the active filter using the same
        # calculated status displayed in the frontend.
        if active is not None and license_active != active:
            continue

        enriched.append(
            business_to_dict(
                biz,
                latest_license,
                current_time
            )
        )

    return {
        "total": len(enriched),
        "businesses": enriched
    }


    


from typing import List, Optional
from fastapi import Query
from sqlalchemy import func

@router.get("/simple", response_model=List[schemas.BusinessSimple])
def list_businesses_simple(
    search: Optional[str] = Query(None, description="Search businesses by name"),
    limit: int = Query(50, ge=1, le=100, description="Max number of results"),
    db: Session = Depends(get_db),
    current_user: UserDisplaySchema = Depends(role_required(["super_admin", "admin"]))
):
    """
    Return a simple list of businesses for dropdowns:

    - Super admin → can search all businesses
    - Admin → only their own business
    - Returns only `id` and `name`
    """

    query = db.query(models.Business.id, models.Business.name)

    # Admin → only their own business
    if "super_admin" not in set(current_user.roles):
        query = query.filter(models.Business.id == current_user.business_id)
    else:
        # Super admin → apply optional search
        if search:
            search_term = f"%{search.strip().lower()}%"
            query = query.filter(func.lower(models.Business.name).ilike(search_term))

    return query.order_by(models.Business.name.asc()).limit(limit).all()

    

@router.get("/{business_id}", response_model=schemas.BusinessOut)
def get_business(
    business_id: int,
    db: Session = Depends(get_db),
    current_user: UserDisplaySchema = Depends(
        role_required(["super_admin", "admin"])
    )
):
    business = db.query(models.Business).filter(
        models.Business.id == business_id
    ).first()

    if not business:
        raise HTTPException(
            status_code=404,
            detail="Business not found"
        )

    roles = set(current_user.roles)

    if (
        "super_admin" not in roles
        and business.id != current_user.business_id
    ):
        raise HTTPException(
            status_code=403,
            detail="Insufficient permissions"
        )

    latest_license = get_latest_license(
        db,
        business.id
    )

    return business_to_dict(
        business,
        latest_license,
        datetime.now(timezone.utc)
    )




@router.put("/{business_id}", response_model=schemas.BusinessOut)
def update_business(
    business_id: int,
    updated: schemas.BusinessUpdate,
    db: Session = Depends(get_db),
    current_user: UserDisplaySchema = Depends(
        role_required(["super_admin", "admin"])
    )
):
    business = db.query(models.Business).filter(
        models.Business.id == business_id
    ).first()

    if not business:
        raise HTTPException(
            status_code=404,
            detail="Business not found"
        )

    roles = set(current_user.roles)

    if (
        "super_admin" not in roles
        and business.id != current_user.business_id
    ):
        raise HTTPException(
            status_code=403,
            detail="Insufficient permissions"
        )

    update_data = updated.dict(exclude_unset=True)

    protected = {"owner_username", "business_id"}

    for field in protected:
        if field in update_data:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot update '{field}'"
            )

    for field, value in update_data.items():
        setattr(business, field, value)

    db.commit()
    db.refresh(business)

    latest_license = get_latest_license(
        db,
        business.id
    )

    return business_to_dict(
        business,
        latest_license,
        datetime.now(timezone.utc)
    )




# -------------------------------
# DELETE BUSINESS - SUPER ADMIN ONLY
# -------------------------------
@router.delete("/{business_id}")
def delete_business(
    business_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(role_required(["super_admin", "admin"]))
):
    roles = set(current_user.roles)

    if "super_admin" not in roles:
        raise HTTPException(status_code=403, detail="Only super admin can delete businesses")

    business = db.query(models.Business).filter(models.Business.id == business_id).first()
    if not business:
        raise HTTPException(status_code=404, detail="Business not found")

    db.delete(business)
    db.commit()

    return {"message": f"Business {business.name} deleted successfully"}