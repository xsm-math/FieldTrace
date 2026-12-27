package shop

type Customer struct {
    ID int64 `gorm:"primaryKey"`
    Name string `gorm:"column:display_name"`
}

type Order struct {
    ID int64 `gorm:"primaryKey"`
    CustomerID int64
    Customer *Customer `gorm:"foreignKey:CustomerID;references:ID"`
}
