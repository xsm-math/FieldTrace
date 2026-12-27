package main

import "testing"

func TestUniqueOnly(t *testing.T) {
	c := fixture(t, map[string]string{"x.go": `
 type Department struct {ID int ~gorm:"primaryKey"~; UID string ~gorm:"uniqueIndex"~; Name string ~gorm:"uniqueIndex:tenant_name"~}
 type Staff struct {ID int ~gorm:"primaryKey"~; DepartmentUID string; DepartmentName string}
 type Ticket struct {ID int ~gorm:"primaryKey"~; DepartmentUID int}
 `})
	if len(c.Links) != 1 || c.Links[0].Rule != "unique-key-name" || c.Links[0].To.Field != "UID" {
		t.Fatal(c.Links)
	}
}
func TestAssociationKey(t *testing.T) {
	c := fixture(t, map[string]string{"x.go": `
 type Region struct {ID int ~gorm:"primary_key"~; Code string ~gorm:"unique"~}
 type Store struct {ID int ~gorm:"primary_key"~; Area string; Region Region ~gorm:"foreignkey:Area;association_foreignkey:Code"~}
 `})
	if len(c.Links) != 1 || c.Links[0].Kind != "declared" || c.Links[0].To.Field != "Code" {
		t.Fatal(c.Links)
	}
}
